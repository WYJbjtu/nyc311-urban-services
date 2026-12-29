"""Local research only. Separate listener and stop token, no forwarding or refresh API."""

import os
from pathlib import Path

from fastapi import FastAPI

from backend.app.api.ai import register
from backend.app.production import production_app
from scripts.cityquery import main

STATE = Path(__file__).resolve().parents[1] / ".local/ai/server"


def development_app() -> FastAPI:
    """Vite serves assets separately on the development origin."""
    from backend.app.main import create_app

    return research_app(create_app(production=True))


def research_app(api: FastAPI | None = None) -> FastAPI:
    os.environ.setdefault("CITYQUERY_AI_PROVIDER", "deepseek")
    os.environ.setdefault("CITYQUERY_AI_RESOURCE_POLICY", "observe")
    app = api or production_app()
    # Configure in the serving process: no subprocess, dotenv copy, URL override or
    # key on argv. Only print public mode information, never exception text.
    if os.getenv("CITYQUERY_RESEARCH") == "1":
        from backend.app.api import basemap, map_layers, neighborhood, research_metrics, transit
        from backend.app.api.v1 import NoQuery
        from backend.app.services.research_status import datasets, status

        datasets()  # Pin the accepted reference editions before serving the first turn.
        app.include_router(research_metrics.router)
        app.include_router(map_layers.router)
        app.include_router(basemap.router)
        app.include_router(transit.router)
        app.include_router(neighborhood.router)
        app.state.neighborhood_review = True

        @app.get("/api/v1/research/status")
        def data_status(_: NoQuery) -> dict:
            return status()

    register(app)
    provider = app.state.strategy.provider
    if provider:
        mode = app.state.strategy.policy.mode
        print(
            f"Research assistant: {provider.name} · {provider.model} · {mode} · "
            f"thinking {provider.reasoning}"
            + (" · adaptive: methodology and execution progress" if provider.adaptive else ""),
            flush=True,
        )
    else:
        print(f"Research assistant disabled: {app.state.configuration_error}", flush=True)
    return app


if __name__ == "__main__":
    main(port=18733, state=STATE, factory=research_app)
