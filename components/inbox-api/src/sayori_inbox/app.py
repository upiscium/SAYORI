"""Application factory for the inbox API."""

from fastapi import FastAPI


def create_app() -> FastAPI:
    app = FastAPI(title="SAYORI inbox", docs_url=None, redoc_url=None, openapi_url=None)

    @app.get("/healthz")
    def healthz() -> dict[str, str]:
        return {"status": "ok"}

    return app
