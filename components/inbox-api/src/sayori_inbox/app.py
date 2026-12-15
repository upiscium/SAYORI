"""Application factory for the inbox API."""

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

from . import api, service
from .db import init_db, resolve_db_path


def create_app(db_path: str | None = None) -> FastAPI:
    app = FastAPI(title="SAYORI inbox", docs_url=None, redoc_url=None, openapi_url=None)
    app.state.db_path = resolve_db_path(db_path)
    init_db(app.state.db_path)

    @app.exception_handler(service.NotFound)
    def _not_found(_: Request, exc: service.NotFound) -> JSONResponse:
        return JSONResponse({"detail": "not found"}, status_code=404)

    @app.exception_handler(service.Conflict)
    def _conflict(_: Request, exc: service.Conflict) -> JSONResponse:
        return JSONResponse({"detail": str(exc)}, status_code=409)

    @app.get("/healthz")
    def healthz() -> dict[str, str]:
        return {"status": "ok"}

    app.include_router(api.browser)
    app.include_router(api.internal)
    return app
