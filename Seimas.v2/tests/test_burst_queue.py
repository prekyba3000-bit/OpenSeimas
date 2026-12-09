"""A burst of readers must queue for a connection, not fail (evaluation PERF-07).

Each worker serves up to 40 requests at once but holds at most POOL_MAX
database connections, and psycopg2's pool raises PoolError rather than waiting
when it is empty. Twenty readers opening one member's page got 500s, which the
client retried, multiplying the load. Measured before/after with
scripts/burst_probe.py: docs/reviews/2026-12-09-eval-perf07.md.
"""
import threading
import time
from unittest.mock import MagicMock

import psycopg2
import pytest
from fastapi import FastAPI, HTTPException
from httpx import ASGITransport, AsyncClient
from psycopg2.pool import PoolError

from backend import core
from backend import main


class _StrictPool:
    """Behaves like ThreadedConnectionPool: raises once maxconn are out."""

    def __init__(self, maxconn):
        self.maxconn = maxconn
        self.out = 0
        self.lock = threading.Lock()

    def getconn(self):
        with self.lock:
            if self.out >= self.maxconn:
                raise PoolError("connection pool exhausted")
            self.out += 1
            return MagicMock()

    def putconn(self, conn, close=False):
        with self.lock:
            self.out -= 1


@pytest.fixture
def one_slot(monkeypatch):
    pool = _StrictPool(1)
    monkeypatch.setattr(core, "get_pool", lambda: pool)
    monkeypatch.setattr(core, "_pool_slots", threading.BoundedSemaphore(1))
    return pool


def test_a_request_beyond_the_pool_waits_for_a_connection(one_slot, monkeypatch):
    monkeypatch.setattr(core, "POOL_WAIT_S", 5.0)
    holding = threading.Event()
    got_second = []

    def first():
        with core.get_db_conn():
            holding.set()
            time.sleep(0.3)

    def second():
        holding.wait()
        with core.get_db_conn() as conn:
            got_second.append(conn)

    t1, t2 = threading.Thread(target=first), threading.Thread(target=second)
    t1.start(); t2.start(); t1.join(); t2.join()

    assert len(got_second) == 1, "the second request must get a connection once the first returns it"


def test_no_connection_within_the_wait_is_a_503_with_retry_after(one_slot, monkeypatch):
    monkeypatch.setattr(core, "POOL_WAIT_S", 0.05)
    with core.get_db_conn():
        with pytest.raises(HTTPException) as exc:
            with core.get_db_conn():
                pass
    assert exc.value.status_code == 503
    assert exc.value.headers and exc.value.headers.get("Retry-After")


@pytest.mark.parametrize("error", [psycopg2.OperationalError("EOF"), ValueError("bad query")])
def test_a_failed_request_gives_its_slot_back(one_slot, monkeypatch, error):
    monkeypatch.setattr(core, "POOL_WAIT_S", 0.05)
    with pytest.raises(type(error)):
        with core.get_db_conn():
            raise error
    with core.get_db_conn() as conn:  # would 503 if the slot leaked
        assert conn is not None


def test_a_failed_checkout_gives_its_slot_back(monkeypatch):
    class _Broken:
        def getconn(self):
            raise psycopg2.OperationalError("could not connect")

    monkeypatch.setattr(core, "get_pool", lambda: _Broken())
    monkeypatch.setattr(core, "_pool_slots", threading.BoundedSemaphore(1))
    monkeypatch.setattr(core, "POOL_WAIT_S", 0.05)
    for _ in range(3):  # the third would 503 if each failure kept its slot
        with pytest.raises(psycopg2.OperationalError):
            with core.get_db_conn():
                pass


def test_the_queue_and_the_pool_have_the_same_size(monkeypatch):
    """If the queue admitted more requests than the pool holds, the pool would
    raise again under load; if fewer, connections would sit idle."""
    captured = {}

    def fake_pool(minconn, maxconn, dsn, **kwargs):
        captured["maxconn"] = maxconn
        return MagicMock()

    monkeypatch.setattr(core, "ThreadedConnectionPool", fake_pool)
    monkeypatch.setattr(core, "_pool", None)
    monkeypatch.setattr(core, "DB_DSN", "postgresql://x/y")
    core.get_pool()
    assert captured["maxconn"] == core.POOL_MAX == core._pool_slots._initial_value


@pytest.mark.asyncio
async def test_a_busy_server_tells_the_client_when_to_retry(monkeypatch):
    """The 503 reaches the wire with Retry-After: the problem-details handler
    used to rebuild the response and drop the exception's headers."""
    monkeypatch.setattr(core, "get_pool", lambda: _StrictPool(0))
    monkeypatch.setattr(core, "_pool_slots", threading.BoundedSemaphore(1))
    monkeypatch.setattr(core, "POOL_WAIT_S", 0.05)
    core._pool_slots.acquire()  # the only slot is taken
    try:
        async with AsyncClient(transport=ASGITransport(app=main.app), base_url="http://test") as ac:
            r = await ac.get("/api/v2/heroes/adb953c5-cb33-4476-8f25-501f44a8b5c1")
    finally:
        core._pool_slots.release()
    assert r.status_code == 503
    assert r.headers.get("retry-after") == "2"
    assert "cache-control" not in r.headers


def _cache_app():
    app = FastAPI()
    app.middleware("http")(main.public_cache_headers)

    @app.get("/api/thing")
    def thing():
        return {"ok": True}

    @app.post("/api/thing")
    def post_thing():
        return {"ok": True}

    @app.get("/api/missing")
    def missing():
        raise HTTPException(status_code=404)

    @app.get("/api/admin/thing")
    def admin_thing():
        return {"ok": True}

    @app.get("/api/internal/thing")
    def internal_thing():
        return {"ok": True}

    return app


@pytest.mark.asyncio
async def test_successful_public_reads_are_cacheable():
    async with AsyncClient(transport=ASGITransport(app=_cache_app()), base_url="http://test") as ac:
        r = await ac.get("/api/thing")
    assert r.headers["cache-control"] == main.PUBLIC_CACHE_CONTROL


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "method,path",
    [("POST", "/api/thing"), ("GET", "/api/missing"), ("GET", "/api/admin/thing"), ("GET", "/api/internal/thing")],
)
async def test_writes_errors_admin_and_internal_are_never_cached(method, path):
    async with AsyncClient(transport=ASGITransport(app=_cache_app()), base_url="http://test") as ac:
        r = await ac.request(method, path)
    assert "cache-control" not in r.headers


# ─── Per-process response cache ──────────────────────────────────────────────

import asyncio  # noqa: E402

from fastapi.middleware.cors import CORSMiddleware  # noqa: E402

from backend import response_cache  # noqa: E402


@pytest.fixture
def cache_on(monkeypatch):
    monkeypatch.setattr(response_cache, "RESPONSE_CACHE_TTL_S", 60.0)
    response_cache.clear()


def _counting_app(status_sequence=None):
    """The real middleware stack shape: cache registered first, CORS around it."""
    app = FastAPI()
    app.middleware("http")(response_cache.public_response_cache)
    app.add_middleware(
        CORSMiddleware,
        allow_origins=["https://a.example", "https://b.example"],
        allow_methods=["GET"],
    )
    calls = {"n": 0}
    statuses = list(status_sequence or [])

    @app.get("/api/profile")
    async def profile(v: str = ""):
        calls["n"] += 1
        await asyncio.sleep(0.05)
        if statuses:
            code = statuses.pop(0)
            if code != 200:
                raise HTTPException(status_code=code)
        return {"computed": calls["n"], "v": v}

    @app.get("/api/admin/thing")
    def admin_thing():
        calls["n"] += 1
        return {"computed": calls["n"]}

    return app, calls


@pytest.mark.asyncio
async def test_a_burst_on_one_url_computes_it_once(cache_on):
    app, calls = _counting_app()
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as ac:
        responses = await asyncio.gather(*(ac.get("/api/profile") for _ in range(20)))
    assert [r.status_code for r in responses] == [200] * 20
    assert {r.json()["computed"] for r in responses} == {1}
    assert calls["n"] == 1


@pytest.mark.asyncio
async def test_a_cached_response_expires(cache_on, monkeypatch):
    app, calls = _counting_app()
    now = [1000.0]
    monkeypatch.setattr(response_cache, "_now", lambda: now[0])
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as ac:
        await ac.get("/api/profile")
        now[0] += 59
        assert (await ac.get("/api/profile")).json()["computed"] == 1
        now[0] += 2
        assert (await ac.get("/api/profile")).json()["computed"] == 2


@pytest.mark.asyncio
async def test_different_queries_are_different_answers(cache_on):
    app, calls = _counting_app()
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as ac:
        a = await ac.get("/api/profile?v=a")
        b = await ac.get("/api/profile?v=b")
    assert (a.json()["v"], b.json()["v"]) == ("a", "b")
    assert calls["n"] == 2


@pytest.mark.asyncio
async def test_an_error_is_neither_stored_nor_shared(cache_on):
    app, calls = _counting_app(status_sequence=[503, 200])
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as ac:
        first, second = await asyncio.gather(ac.get("/api/profile"), ac.get("/api/profile"))
        third = await ac.get("/api/profile")
    assert sorted([first.status_code, second.status_code]) == [200, 503]
    assert third.status_code == 200 and calls["n"] == 2


@pytest.mark.asyncio
async def test_admin_routes_are_never_served_from_the_cache(cache_on):
    app, calls = _counting_app()
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as ac:
        await ac.get("/api/admin/thing")
        await ac.get("/api/admin/thing")
    assert calls["n"] == 2


@pytest.mark.asyncio
async def test_each_origin_gets_its_own_cors_header_from_a_cached_response(cache_on):
    app, calls = _counting_app()
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as ac:
        a = await ac.get("/api/profile", headers={"Origin": "https://a.example"})
        b = await ac.get("/api/profile", headers={"Origin": "https://b.example"})
    assert calls["n"] == 1
    assert a.headers["access-control-allow-origin"] == "https://a.example"
    assert b.headers["access-control-allow-origin"] == "https://b.example"


def test_the_app_runs_the_cache_inside_cors():
    """Starlette's user_middleware lists the outermost first."""
    names = [m.cls.__name__ if hasattr(m.cls, "__name__") else str(m.cls) for m in main.app.user_middleware]
    dispatches = [m.kwargs.get("dispatch") for m in main.app.user_middleware]
    cors_at = names.index("CORSMiddleware")
    cache_at = dispatches.index(response_cache.public_response_cache)
    assert cors_at < cache_at


def test_the_cache_stays_within_its_byte_budget(monkeypatch):
    monkeypatch.setattr(response_cache, "MAX_BYTES", 10)
    response_cache.clear()
    for key in ("a", "b", "c"):
        response_cache._store(key, (0.0, [], b"12345"))
    assert list(response_cache._cache) == ["b", "c"]
    assert response_cache._cache_bytes == 10
