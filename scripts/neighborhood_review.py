"""Dedicated loopback-only production-build review. Never point the tunnel here."""

import uvicorn
from fastapi import FastAPI

from backend.app.api.neighborhood import router
from backend.app.production import production_app


def review_app() -> FastAPI:
    app = production_app()
    app.include_router(router)
    app.state.neighborhood_review = True
    return app


if __name__ == "__main__":
    uvicorn.run(
        review_app(),
        host="127.0.0.1",
        port=18732,
        proxy_headers=False,
        access_log=False,
        limit_concurrency=32,
    )
