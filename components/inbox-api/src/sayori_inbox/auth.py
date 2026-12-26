"""Access control: the gate in front of `/api/*`, `/internal/*`, `/muse/*` and
`/hosts/*`; login / logout."""

import logging
from collections.abc import Awaitable, Callable
from typing import Annotated, Any

from fastapi import APIRouter, Body, FastAPI, Request, Response
from fastapi.responses import JSONResponse
from starlette.concurrency import run_in_threadpool

from . import passphrase, sessions
from .config import Settings
from .internal_auth import check_bearer
from .ratelimit import Blocked, LoginLimiter

logger = logging.getLogger(__name__)

SAFE_METHODS = frozenset({"GET", "HEAD", "OPTIONS"})
LOGIN_PATH = "/api/session"
MUSE_MAX_BODY = 256 * 1024
HOST_MAX_BODY = 128 * 1024

router = APIRouter(prefix="/api")


def _deny(status: int, detail: str) -> JSONResponse:
    return JSONResponse({"detail": detail}, status_code=status)


def _under(path: str, prefix: str) -> bool:
    return path == prefix or path.startswith(prefix + "/")


def install_gate(app: FastAPI) -> None:
    """Check every request before routing, so paths with no route are closed too."""

    @app.middleware("http")
    async def gate(
        request: Request, call_next: Callable[[Request], Awaitable[Response]]
    ) -> Response:
        settings: Settings = request.app.state.settings
        path = request.url.path
        if _under(path, "/internal"):
            if not settings.internal_token:
                return _deny(503, "internal token is not configured")
            if not check_bearer(request.headers.get("authorization"), settings.internal_token):
                return _deny(401, "unauthorized")
        elif _under(path, "/muse"):
            refused = _muse_gate(request, settings)
            if refused is not None:
                return refused
        elif _under(path, "/hosts"):
            refused = _host_gate(request, settings)
            if refused is not None:
                return refused
        elif _under(path, "/api"):
            if request.method not in SAFE_METHODS:
                origin = request.headers.get("origin")
                if origin is None or origin not in settings.allowed_origins:
                    return _deny(403, "origin not allowed")
            if not (request.method == "POST" and path == LOGIN_PATH):
                valid = await run_in_threadpool(
                    sessions.is_valid,
                    request.app.state.db_path,
                    request.cookies.get(sessions.COOKIE_NAME),
                    request.app.state.clock(),
                )
                if not valid:
                    return _deny(401, "unauthorized")
        return await call_next(request)


def _muse_gate(request: Request, settings: Settings) -> JSONResponse | None:
    """`/muse/*`: 澪's own token (never the internal one), a limit on wrong tokens per source
    address, and a limit on the size of what she sends."""
    if not settings.muse_token:
        return _deny(503, "muse token is not configured")
    source = request.client.host if request.client else "unknown"
    limiter: LoginLimiter = request.app.state.muse_limiter
    given = request.headers.get("authorization")
    try:
        ok = limiter.attempt(source, lambda: check_bearer(given, settings.muse_token))
    except Blocked:
        logger.warning("muse refused (too many wrong tokens) from %s", source)
        return _deny(429, "too many wrong tokens")
    if not ok:
        logger.warning("muse token wrong from %s", source)
        return _deny(401, "unauthorized")
    return _too_large(request, MUSE_MAX_BODY)


def _host_gate(request: Request, settings: Settings) -> JSONResponse | None:
    """`/hosts/*`: each host has a token of its own, which also says which host it is.

    Wrong tokens are not counted: behind the relay all hosts have one source address, so one
    host with an old token would shut the others out. The tokens are too long to guess."""
    if not settings.host_tokens:
        return _deny(503, "host tokens are not configured")
    given = request.headers.get("authorization")
    # Every token is compared, so the time does not tell which one was close.
    found = [name for name, token in settings.host_tokens.items() if check_bearer(given, token)]
    if not found:
        return _deny(401, "unauthorized")
    request.state.host = found[0]
    return _too_large(request, HOST_MAX_BODY)


def _too_large(request: Request, limit: int) -> JSONResponse | None:
    if request.method not in SAFE_METHODS:
        length = request.headers.get("content-length", "")
        if not length.isdigit():
            return _deny(411, "content-length is required")
        if int(length) > limit:
            return _deny(413, "too large")
    return None


# The body is taken as raw JSON, not as a model: a validation error would echo the input
# (the passphrase) back in the 422 response.
@router.post("/session", status_code=204)
def login(request: Request, body: Annotated[Any, Body()] = None) -> Response:
    state = request.app.state
    settings: Settings = state.settings
    if not passphrase.is_usable(settings.passphrase_hash):
        return _deny(503, "passphrase is not configured")
    given = body.get("passphrase") if isinstance(body, dict) else None
    if not isinstance(given, str) or set(body) != {"passphrase"}:
        return _deny(422, "passphrase is required")
    source = request.client.host if request.client else "unknown"
    limiter: LoginLimiter = state.login_limiter
    try:
        ok = limiter.attempt(
            source, lambda: passphrase.verify_passphrase(given, settings.passphrase_hash)
        )
    except Blocked:
        logger.warning("login refused (too many failures) from %s", source)
        return _deny(429, "too many failed logins")
    if not ok:
        logger.warning("login failed from %s", source)
        return _deny(401, "unauthorized")
    token = sessions.create(state.db_path, state.clock())
    response = Response(status_code=204)
    response.set_cookie(
        sessions.COOKIE_NAME,
        token,
        max_age=sessions.MAX_AGE_SECONDS,
        path="/",
        httponly=True,
        samesite="strict",
        secure=settings.cookie_secure,
    )
    return response


@router.delete("/session", status_code=204)
def logout(request: Request) -> Response:
    settings: Settings = request.app.state.settings
    sessions.revoke(request.app.state.db_path, request.cookies.get(sessions.COOKIE_NAME))
    response = Response(status_code=204)
    response.delete_cookie(
        sessions.COOKIE_NAME,
        path="/",
        httponly=True,
        samesite="strict",
        secure=settings.cookie_secure,
    )
    return response
