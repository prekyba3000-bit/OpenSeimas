"""Per-process cache for successful public GETs (evaluation PERF-07).

Public figures change once a day, at the gated publish, yet every reader's
request recomputed them: a news burst on one member meant fifty identical
profile computations queueing for ten connections. Here the first request for a
URL computes, readers who ask for the same URL meanwhile wait for that result,
and everyone in the next RESPONSE_CACHE_TTL_S seconds gets it too.

The staleness bound matches the Cache-Control max-age that browsers already
get (backend.main.PUBLIC_CACHE_CONTROL): after a publish, a figure can be up to
a minute old, never more.

Only 200 responses are stored. An error is never shared: a reader who was
waiting on a request that failed makes their own.

Register it inside CORSMiddleware, so the cached response never carries
another origin's CORS headers.
"""
from __future__ import annotations

import asyncio
import time
from collections import OrderedDict
from typing import Optional, Tuple

from starlette.requests import Request
from starlette.responses import Response

RESPONSE_CACHE_TTL_S = 60.0
# Per worker. The largest public payload (a day's votes) is a few hundred KB.
MAX_BYTES = 32 * 1024 * 1024
MAX_ENTRY_BYTES = 1024 * 1024
UNCACHED_PREFIXES = ("/api/admin", "/api/internal")

_Entry = Tuple[float, list, bytes]  # expires_at, raw headers, body
_cache: "OrderedDict[str, _Entry]" = OrderedDict()
_cache_bytes = 0
_inflight: dict = {}


def _now() -> float:
    return time.monotonic()


def is_cacheable_request(request: Request) -> bool:
    path = request.url.path
    return (
        request.method == "GET"
        and path.startswith("/api/")
        and not path.startswith(UNCACHED_PREFIXES)
    )


def clear() -> None:
    global _cache_bytes
    _cache.clear()
    _inflight.clear()
    _cache_bytes = 0


def _store(key: str, entry: _Entry) -> None:
    global _cache_bytes
    old = _cache.pop(key, None)
    if old is not None:
        _cache_bytes -= len(old[2])
    _cache[key] = entry
    _cache_bytes += len(entry[2])
    while _cache_bytes > MAX_BYTES and _cache:
        _, evicted = _cache.popitem(last=False)
        _cache_bytes -= len(evicted[2])


def _respond(entry: _Entry) -> Response:
    response = Response(content=entry[2], status_code=200)
    response.raw_headers = list(entry[1])
    return response


async def public_response_cache(request: Request, call_next):
    ttl = RESPONSE_CACHE_TTL_S
    if ttl <= 0 or not is_cacheable_request(request):
        return await call_next(request)

    key = request.url.path + "?" + request.url.query
    hit = _cache.get(key)
    if hit is not None and hit[0] > _now():
        _cache.move_to_end(key)
        return _respond(hit)

    pending: Optional[asyncio.Future] = _inflight.get(key)
    if pending is not None:
        entry = await asyncio.shield(pending)
        if entry is not None:
            return _respond(entry)
        # The request we waited on failed. Start over: one of the readers who
        # waited becomes the next to compute, and its answer is kept.
        return await public_response_cache(request, call_next)

    future = asyncio.get_running_loop().create_future()
    _inflight[key] = future
    entry: Optional[_Entry] = None
    try:
        response = await call_next(request)
        if response.status_code != 200:
            return response
        body = b"".join([chunk async for chunk in response.body_iterator])
        headers = list(response.raw_headers)
        entry = (_now() + ttl, headers, body)
        if len(body) <= MAX_ENTRY_BYTES:  # too big to keep, but still shared with waiters
            _store(key, entry)
        rebuilt = Response(content=body, status_code=200)
        rebuilt.raw_headers = headers
        return rebuilt
    finally:
        _inflight.pop(key, None)
        if not future.done():
            future.set_result(entry)
