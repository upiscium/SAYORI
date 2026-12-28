"""Application factory for the inbox API."""

import time
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

from . import api, auth, hosts_api, jobs, service, worker_api
from .config import load_settings
from .db import held_open, init_db, resolve_db_path
from .health import check as check_health
from .ratelimit import LoginLimiter


@asynccontextmanager
async def _lifespan(app: FastAPI) -> AsyncIterator[None]:
    with held_open(app.state.db_path):
        yield


def create_app(db_path: str | None = None, clock: Callable[[], float] = time.time) -> FastAPI:
    """`clock` returns the time in epoch seconds (session expiry and the login limit use it)."""
    app = FastAPI(
        title="SAYORI inbox", docs_url=None, redoc_url=None, openapi_url=None, lifespan=_lifespan
    )
    app.state.db_path = resolve_db_path(db_path)
    app.state.settings = load_settings()
    app.state.clock = clock
    app.state.started_at = clock()
    app.state.login_limiter = LoginLimiter(clock)
    app.state.muse_limiter = LoginLimiter(clock)
    init_db(app.state.db_path)
    auth.install_gate(app)

    @app.exception_handler(service.NotFound)
    def _not_found(_: Request, exc: service.NotFound) -> JSONResponse:
        return JSONResponse({"detail": "not found"}, status_code=404)

    @app.exception_handler(service.Conflict)
    def _conflict(_: Request, exc: service.Conflict) -> JSONResponse:
        return JSONResponse({"detail": str(exc)}, status_code=409)

    @app.exception_handler(jobs.NotFound)
    def _job_not_found(_: Request, exc: jobs.NotFound) -> JSONResponse:
        return JSONResponse({"detail": "not found"}, status_code=404)

    @app.exception_handler(jobs.Conflict)
    def _job_conflict(_: Request, exc: jobs.Conflict) -> JSONResponse:
        return JSONResponse({"detail": str(exc)}, status_code=409)

    @app.get("/healthz")
    def healthz() -> dict[str, str]:
        return {"status": "ok"}

    @app.get("/health")
    def health(request: Request) -> JSONResponse:
        """Whether the work can be done (`/healthz` only says the process answers)."""
        status, checks = check_health(
            request.app.state.db_path, request.app.state.settings, request.app.state.clock()
        )
        code = 503 if status == "failed" else 200
        return JSONResponse({"status": status, "checks": checks}, status_code=code)

    app.include_router(auth.router)
    app.include_router(api.browser)
    app.include_router(api.internal)
    app.include_router(api.muse)
    app.include_router(worker_api.browser)
    app.include_router(worker_api.internal)
    app.include_router(hosts_api.browser)
    app.include_router(hosts_api.internal)
    app.include_router(hosts_api.host)
    return app
