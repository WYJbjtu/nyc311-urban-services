from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

from backend.app.api.v1 import router
from backend.app.db.reader import DatabaseUnavailable, Reader, SchemaUnavailable, create_pool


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


app = FastAPI(title="NYC 311 Urban Services", lifespan=lifespan)
app.include_router(router)


@app.exception_handler(DatabaseUnavailable)
@app.exception_handler(SchemaUnavailable)
async def read_failure(request: Request, exc: Exception) -> JSONResponse:
    reason = "schema_unavailable" if isinstance(exc, SchemaUnavailable) else "database_unavailable"
    return JSONResponse({"detail": reason}, status_code=503)


@app.get("/health")
def health() -> dict[str, str]:
    """Process liveness only; do not require a database for this endpoint."""
    return {"status": "ok"}
