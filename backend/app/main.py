from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

from backend.app.api.v1 import router
from backend.app.db.reader import (
    DatabaseUnavailable,
    QueryTimeout,
    Reader,
    SchemaUnavailable,
    create_pool,
)


@asynccontextmanager
async def lifespan(application: FastAPI) -> AsyncIterator[None]:
    try:
        engine = create_pool()  # Lazy pool: no socket opened until first checkout.
    except (KeyError, ValueError):
        engine = None  # Missing local config must not take down liveness.
    application.state.reader = Reader(engine)
    try:
        yield
    finally:
        if engine is not None:
            engine.dispose()


async def read_failure(request: Request, exc: Exception) -> JSONResponse:
    reason = "schema_unavailable" if isinstance(exc, SchemaUnavailable) else "database_unavailable"
    if isinstance(exc, QueryTimeout):
        reason = "query_timeout"
    return JSONResponse({"detail": reason}, status_code=503)


def health() -> dict[str, str]:
    """Process liveness only; do not require a database for this endpoint."""
    return {"status": "ok"}


def create_app(*, production: bool = False) -> FastAPI:
    """Share the API, reader lifecycle and sanitized failures across both profiles."""
    api = FastAPI(
        title="NYC 311 Urban Services",
        lifespan=lifespan,
        debug=False,
        openapi_url=None if production else "/openapi.json",
        docs_url=None if production else "/docs",
        redoc_url=None if production else "/redoc",
        redirect_slashes=not production,
    )
    api.add_exception_handler(DatabaseUnavailable, read_failure)
    api.add_exception_handler(SchemaUnavailable, read_failure)
    api.include_router(router)
    api.add_api_route("/health", health, methods=["GET"])
    return api


# Existing development/import entry point. No frontend build or DB needed on import.
app = create_app()
