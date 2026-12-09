"""Shared runtime infrastructure: config, DB pool, caches, rate limiting, auth, scheduler.

All patchable callables live here — tests monkeypatch backend.core.* and every
router resolves these names through thin proxies, so patches propagate.
"""
from fastapi import HTTPException
from contextlib import contextmanager
from dataclasses import dataclass
import hmac
import psycopg2
from psycopg2.extras import RealDictCursor
from psycopg2.pool import ThreadedConnectionPool
import os
import sys
import time
import threading
import logging
import uuid
from typing import Optional
from collections import defaultdict

logger = logging.getLogger("seimas.api")

try:
    from backend.hero_engine import (
        calculate_hero_profile,
        calculate_all_hero_profiles,
        calculate_all_hero_profiles_fast,
    )
except ImportError:
    from hero_engine import (
        calculate_hero_profile,
        calculate_all_hero_profiles,
        calculate_all_hero_profiles_fast,
    )
# Add root directory to sys.path to allow importing ingestion scripts
sys.path.append(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

try:
    from pipeline.ingest_seimas import sync_db as sync_mps
    from pipeline.ingest_votes_v2 import sync_votes
except ImportError as e:
    print(f"Warning: Could not import ingestion scripts: {e}")
    sync_mps = None
    sync_votes = None

_leaderboard_cache = {
    "entries": {},
}
_leaderboard_cache_lock = threading.Lock()
CACHE_DURATION_SEC = 3600


ALLOWED_ORIGINS = [
    "http://localhost:5173",
    "http://127.0.0.1:5173",
    "http://localhost:3000",
    "https://dashboard-tawny-tau-42.vercel.app",
    "https://seimas-v2.vercel.app",
    "https://open-seimas-dashboard.vercel.app",
    "tauri://localhost",
    # Capacitor Android WebView. With server.androidScheme "https" the app is
    # served from https://localhost, so that — not a localhost dev port — is the
    # Origin the packaged app sends. iOS would additionally need
    # "capacitor://localhost"; there is no iOS build, so it is not listed.
    "https://localhost",
]

# Article 55 of the Constitution: the Seimas consists of 141 members. This is a
# constitutional fact, not a row count — it must never be derived from the
# database, or a term with an unfilled seat would silently redefine the size of
# parliament. Seats can be vacant; the chamber is still 141.
SEIMAS_SEATS_TOTAL = 141

DB_DSN = os.getenv("DB_DSN")
SYNC_SECRET = os.getenv("SYNC_SECRET")
SUMMARY_DRAFT_SECRET = os.getenv("SUMMARY_DRAFT_SECRET")
SUMMARY_APPROVE_SECRET = os.getenv("SUMMARY_APPROVE_SECRET")
SUMMARY_APPROVER_NAME = os.getenv("SUMMARY_APPROVER_NAME")

if not SYNC_SECRET:
    print("WARNING: SYNC_SECRET not set — admin endpoints will reject all requests")

# Rate limiter (60 requests per minute per IP)
RATE_LIMIT = 60
RATE_WINDOW = 60
_rate_tracker: dict = defaultdict(list)


def client_ip(request) -> str:
    """Caller's IP as seen past the platform proxy.

    Render terminates TLS at its own proxy, so request.client.host is that
    proxy for every visitor — keying the limiter on it puts all users in one
    bucket, which throttles everyone at once and throttles an abuser not at
    all. The left-most X-Forwarded-For entry is the originating client.

    That entry is caller-supplied and therefore spoofable, so this is
    best-effort throttling, not an access control. The anonymous correction
    write also has a database-enforced global budget that does not use this key.
    """
    forwarded = request.headers.get("x-forwarded-for") if request.headers else None
    if forwarded:
        first = forwarded.split(",")[0].strip()
        if first:
            return first
    return request.client.host if request.client else "unknown"


def check_rate_limit(ip: str) -> bool:
    now = time.time()
    recent = [t for t in _rate_tracker[ip] if now - t < RATE_WINDOW]
    if len(recent) >= RATE_LIMIT:
        _rate_tracker[ip] = recent
        return False
    recent.append(now)
    _rate_tracker[ip] = recent
    # Evict IPs whose window has fully expired; without this the tracker grows
    # unbounded for the life of the process.
    if len(_rate_tracker) > 1024:
        for stale in [k for k, v in _rate_tracker.items() if not v or now - v[-1] >= RATE_WINDOW]:
            del _rate_tracker[stale]
    return True


def _table_exists(cur, table_name: str) -> bool:
    """Safe table existence check for optional pipeline tables."""
    cur.execute("SELECT to_regclass(%s) AS reg", (f"public.{table_name}",))
    return cur.fetchone()["reg"] is not None


def require_uuid(value: str, detail: str = "MP not found") -> str:
    """A path id that cannot be a uuid names nothing: 404, before any query.

    Passed straight into `%s::uuid`, a malformed id made Postgres refuse the
    cast and the route answer 500 — which the dashboard retries and toasts as
    a failure, instead of rendering „not found".
    """
    try:
        return str(uuid.UUID(value))
    except ValueError:
        raise HTTPException(status_code=404, detail=detail)


def require_int(value: str, detail: str) -> int:
    """The integer counterpart, for `/api/votes/{vote_id}`. Out of the
    `integer` column's range is as malformed as not a number."""
    try:
        n = int(value)
    except ValueError:
        raise HTTPException(status_code=404, detail=detail)
    if not -2**31 <= n < 2**31:
        raise HTTPException(status_code=404, detail=detail)
    return n


def _record_admin_write(cur, route: str, credential_id: str, entity_type: str, entity_id=None) -> None:
    cur.execute(
        """
        INSERT INTO admin_audit_log (route, credential_id, entity_type, entity_id)
        VALUES (%s, %s, %s, %s)
        """,
        (route, credential_id, entity_type, str(entity_id) if entity_id is not None else None),
    )


@dataclass(frozen=True)
class AdminIdentity:
    credential_id: str
    display_name: str


def _bearer_token(authorization: Optional[str]) -> str:
    if not authorization:
        raise HTTPException(status_code=401, detail="Unauthorized")
    scheme, separator, token = authorization.partition(" ")
    if scheme.lower() != "bearer" or not separator or not token:
        raise HTTPException(status_code=401, detail="Unauthorized")
    return token


def _secret_matches(token: str, secret: Optional[str]) -> bool:
    return bool(secret) and hmac.compare_digest(token.encode(), secret.encode())


def _require_admin_auth(authorization: Optional[str]) -> AdminIdentity:
    """Require the general admin credential; it cannot approve summaries."""
    if not SYNC_SECRET:
        raise HTTPException(status_code=503, detail="Admin endpoints disabled — SYNC_SECRET not configured")
    if any(_secret_matches(SYNC_SECRET, other) for other in (SUMMARY_DRAFT_SECRET, SUMMARY_APPROVE_SECRET)):
        raise HTTPException(status_code=503, detail="Admin credentials must be distinct")
    token = _bearer_token(authorization)
    if not _secret_matches(token, SYNC_SECRET):
        raise HTTPException(status_code=401, detail="Unauthorized")
    return AdminIdentity("sync", "SYNC_SECRET")


def _require_summary_draft_auth(authorization: Optional[str]) -> AdminIdentity:
    if not SUMMARY_DRAFT_SECRET and not SYNC_SECRET:
        raise HTTPException(status_code=503, detail="Summary drafting is not configured")
    if SUMMARY_DRAFT_SECRET and any(
        _secret_matches(SUMMARY_DRAFT_SECRET, other) for other in (SYNC_SECRET, SUMMARY_APPROVE_SECRET)
    ):
        raise HTTPException(status_code=503, detail="Summary drafting credential must be distinct")
    token = _bearer_token(authorization)
    if _secret_matches(token, SUMMARY_DRAFT_SECRET):
        return AdminIdentity("summary_draft", "SUMMARY_DRAFT_SECRET")
    if _secret_matches(token, SYNC_SECRET):
        return AdminIdentity("sync", "SYNC_SECRET")
    raise HTTPException(status_code=401, detail="Unauthorized")


def _require_summary_approval_auth(authorization: Optional[str]) -> AdminIdentity:
    if not SUMMARY_APPROVE_SECRET or not SUMMARY_APPROVER_NAME:
        raise HTTPException(
            status_code=503,
            detail="Summary approval requires SUMMARY_APPROVE_SECRET and SUMMARY_APPROVER_NAME",
        )
    if any(_secret_matches(SUMMARY_APPROVE_SECRET, other) for other in (SYNC_SECRET, SUMMARY_DRAFT_SECRET)):
        raise HTTPException(status_code=503, detail="Summary approval credential must be distinct")
    token = _bearer_token(authorization)
    if not _secret_matches(token, SUMMARY_APPROVE_SECRET):
        raise HTTPException(status_code=401, detail="Unauthorized")
    name = SUMMARY_APPROVER_NAME.strip()
    if not name:
        raise HTTPException(status_code=503, detail="SUMMARY_APPROVER_NAME must not be blank")
    return AdminIdentity(f"summary_approver:{name}", name)


# Connection pool (lazy init)
_pool = None
_pool_lock = threading.Lock()

# Each worker serves up to 40 requests at once (anyio's thread limit) but holds
# at most POOL_MAX connections, and psycopg2's pool raises rather than waits
# when it is empty. A news burst — twenty readers opening one member's page —
# therefore turned into 500s, which the client retried, multiplying the load
# (evaluation PERF-07). A request now queues for a connection and gets a 503
# with Retry-After only if none frees up within POOL_WAIT_S.
POOL_MAX = 10
POOL_WAIT_S = 5.0
_pool_slots = threading.BoundedSemaphore(POOL_MAX)


def get_pool():
    global _pool
    if _pool is not None or not DB_DSN:
        return _pool
    # A burst that wakes a sleeping instance arrives all at once; without the
    # lock each first request could open its own pool and leak the others.
    with _pool_lock:
        if _pool is not None:
            return _pool
        try:
            # TCP keepalives so Neon does not silently drop an idle connection.
            # Neon closes idle sessions; the pool then hands out a socket whose
            # far end is already gone and the query dies with
            # "SSL SYSCALL error: EOF detected". This site is quiet by nature —
            # a civic dashboard is idle most of the day — so that is the normal
            # case, not an edge one. Probing every 30s keeps the session alive
            # and costs nothing measurable.
            _pool = ThreadedConnectionPool(
                2, POOL_MAX, DB_DSN,
                keepalives=1,
                keepalives_idle=30,
                keepalives_interval=10,
                keepalives_count=3,
            )
        except Exception as e:
            print(f"Failed to create connection pool: {e}")
    return _pool


@contextmanager
def get_db_conn():
    """Context manager for database connections with automatic return to pool."""
    pool = get_pool()
    if not pool:
        yield None
        return
    if not _pool_slots.acquire(timeout=POOL_WAIT_S):
        raise HTTPException(
            status_code=503,
            detail="Server busy, try again shortly",
            headers={"Retry-After": "2"},
        )
    conn = None
    discard = False
    try:
        conn = pool.getconn()
        conn.cursor_factory = RealDictCursor
        yield conn
    except psycopg2.OperationalError as e:
        # The connection is dead, not merely unlucky. Returning it to the pool
        # hands the same corpse to the next request, so a single dropped socket
        # becomes a run of 500s rather than one. Discard it instead; the pool
        # opens a fresh one on demand.
        discard = True
        print(f"Database connection dropped, discarding from pool: {e}")
        raise
    except Exception as e:
        print(f"Database connection error: {e}")
        raise
    finally:
        if conn:
            # close=True evicts rather than returns.
            pool.putconn(conn, close=discard)
        _pool_slots.release()


def _audit_admin_action(route: str, identity: AdminIdentity, entity_type: str, entity_id=None) -> None:
    with get_db_conn() as conn:
        if not conn:
            raise HTTPException(status_code=500, detail="Database connection failed")
        with conn.cursor() as cur:
            if not _table_exists(cur, "admin_audit_log"):
                raise HTTPException(status_code=503, detail="Admin audit log is unavailable")
            _record_admin_write(cur, route, identity.credential_id, entity_type, entity_id)
        conn.commit()


# ─── API Endpoints ───────────────────────────────────────────────────────────

