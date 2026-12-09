"""FastAPI app assembly: middleware, exception handlers, routers.

Import surface kept stable: `backend.main:app` is the gunicorn/uvicorn target.
Runtime helpers live in backend.core; monkeypatch backend.core.* in tests.
"""
from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import Response, JSONResponse
from fastapi.middleware.cors import CORSMiddleware
from fastapi.exceptions import RequestValidationError
import os
from typing import Dict, Optional, Any

from backend import core, response_cache
from backend.core import (  # noqa: F401 — re-exported for backward compatibility
    ALLOWED_ORIGINS,
    DB_DSN,
    SYNC_SECRET,
    _leaderboard_cache,
    _leaderboard_cache_lock,
    get_pool,
    get_db_conn,
    check_rate_limit,
    _table_exists,
    _require_admin_auth,
    calculate_hero_profile,
    calculate_all_hero_profiles,
    calculate_all_hero_profiles_fast,
    sync_mps,
    sync_votes,
    logger,
)
from backend.routes_public import router as public_router
from backend.routes_heroes import router as heroes_router
from backend.routes_forensics import router as forensics_router
from backend.routes_admin import router as admin_router
from backend.routes_meta import router as meta_router
from backend.routes_trust import router as trust_router
from backend.routes_data_health import router as data_health_router


# No lifespan refresh thread (evaluation ARC-01): the API used to refresh the
# published views every 30 minutes in each worker, ungated. Views change only in
# backend.publish, after the data-quality gate.
app = FastAPI(title="Skaidrus Seimas API")

# Inside CORS (registered before it, so CORS wraps it): a cached response must
# never carry the CORS headers computed for another origin.
app.middleware("http")(response_cache.public_response_cache)

# Exact origins, and no credentials.
#
# `allow_origin_regex=r"https://dashboard.*\.vercel\.app"` matched any Vercel
# project whose name begins with "dashboard" — anyone's, not just ours, since
# that namespace is open to registration. It is not an authentication bypass
# (admin routes take a Bearer token, which CORS never hands out) but it is a
# browser trust policy far wider than the three deployments that exist, all of
# which are already named in ALLOWED_ORIGINS.
#
# `allow_credentials=True` is dropped for the same reason: nothing in the
# dashboard, the Tauri build or the Android WebView sends cookies or
# credentialed requests, so it granted an ability no client uses.
#
# A preview deployment can be allowed deliberately with CORS_EXTRA_ORIGINS
# (comma-separated) rather than by opening a wildcard.
_extra_origins = [
    o.strip() for o in os.getenv("CORS_EXTRA_ORIGINS", "").split(",") if o.strip()
]
app.add_middleware(
    CORSMiddleware,
    allow_origins=core.ALLOWED_ORIGINS + _extra_origins,
    allow_methods=["GET", "POST", "OPTIONS"],
    allow_headers=["*"],
    allow_credentials=False,
)


# Public figures change once a day, at the gated publish. Let a browser reuse a
# response for a minute and serve it stale while it refetches, so a reader who
# reloads or opens a second tab does not cost another computation (evaluation
# PERF-07). Only successful public GETs: admin and internal routes, errors and
# writes are never cached.
# The server keeps the same response for the same minute (backend.response_cache).
PUBLIC_CACHE_CONTROL = "public, max-age=60, stale-while-revalidate=600"


@app.middleware("http")
async def public_cache_headers(request: Request, call_next):
    response = await call_next(request)
    if (
        response.status_code == 200
        and response_cache.is_cacheable_request(request)
        and "cache-control" not in response.headers
    ):
        response.headers["Cache-Control"] = PUBLIC_CACHE_CONTROL
    return response


def _problem_details(
    *,
    status: int,
    title: str,
    detail: str,
    instance: str,
    type_uri: str = "about:blank",
    extra: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    payload: Dict[str, Any] = {
        "type": type_uri,
        "title": title,
        "status": status,
        "detail": detail,
        "instance": instance,
    }
    if extra:
        payload.update(extra)
    return payload


@app.exception_handler(HTTPException)
async def http_exception_handler(request: Request, exc: HTTPException):
    title = "HTTP Error"
    if exc.status_code == 404:
        title = "Not Found"
    elif exc.status_code == 429:
        title = "Too Many Requests"
    elif exc.status_code >= 500:
        title = "Internal Server Error"
    detail = str(exc.detail) if exc.detail else "Request failed"
    payload = _problem_details(
        status=exc.status_code,
        title=title,
        detail=detail,
        instance=request.url.path,
    )
    return JSONResponse(status_code=exc.status_code, content=payload, headers=exc.headers)


@app.exception_handler(RequestValidationError)
async def validation_exception_handler(request: Request, exc: RequestValidationError):
    payload = _problem_details(
        status=422,
        title="Validation Error",
        detail="Request validation failed",
        instance=request.url.path,
        type_uri="https://openseimas.local/problems/validation-error",
        extra={"errors": exc.errors()},
    )
    return JSONResponse(status_code=422, content=payload)


@app.exception_handler(Exception)
async def unhandled_exception_handler(request: Request, exc: Exception):
    print(f"Unhandled exception at {request.url.path}: {exc}")
    payload = _problem_details(
        status=500,
        title="Internal Server Error",
        detail="Unexpected server error",
        instance=request.url.path,
    )
    return JSONResponse(status_code=500, content=payload)

# Suppress browser 404s for common static files
@app.get("/favicon.ico", include_in_schema=False)
def favicon():
    return Response(status_code=204)

@app.get("/robots.txt", include_in_schema=False)
def robots():
    return Response("User-agent: *\nDisallow: /api/", media_type="text/plain")


app.include_router(public_router)
app.include_router(heroes_router)
app.include_router(forensics_router)
app.include_router(admin_router)
app.include_router(meta_router)
app.include_router(data_health_router)
app.include_router(trust_router)
