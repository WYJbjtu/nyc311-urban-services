"""Aggregate workspace endpoint registered only by the local research launcher."""

import hashlib
import json
import os
import sqlite3
from pathlib import Path
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response
from pydantic import Field
from starlette.concurrency import run_in_threadpool

from backend.app.ai import rentals
from backend.app.ai.semantic import InvalidAction, Unverified
from backend.app.api.reads import read
from backend.app.api.v1 import DB, NoQuery, unique_parameters
from backend.app.schemas.query import Parameters
from backend.app.schemas.research_metrics import WITH_REQUESTS, MetricQuery, MetricResult
from backend.app.services import research_metrics

router = APIRouter(prefix="/api/v1/research", dependencies=[Depends(unique_parameters)])


@router.get("/landmarks")
def landmarks(_: NoQuery, response: Response) -> list[dict]:
    """Only published orientation points. No street lookups, stations or request data."""
    if os.getenv("CITYQUERY_RESEARCH") != "1":
        raise HTTPException(404, "research_only")
    root = Path(__file__).resolve().parents[1] / "ai"
    data = (root / "public_landmarks.json").read_bytes()
    if (
        hashlib.sha256(data).hexdigest()
        != json.loads((root / "public_sides.json").read_bytes())["index_sha256"]
    ):
        raise HTTPException(503, "landmarks_unavailable")
    response.headers["Cache-Control"] = "private, max-age=3600"
    return [
        dict(
            name=name.replace("'S", "'s").replace(" Of ", " of ").replace("Nyu ", "NYU "),
            lat=lat,
            lon=lon,
            group=src.split(":")[0],
        )
        for src, name, lat, lon, _ in json.loads(data)
        if src.split(":")[0] in {"atlas", "oti", "dot"}
    ]


class Standard(Parameters):
    postal_code: str | None = Field(None, pattern="^[0-9]{5}$")


@router.get("/hud")
def standards(query: Annotated[Standard, Query()], response: Response) -> dict:
    """Public standards for one selected ZIP or the metro, never commercial observations."""
    if os.getenv("CITYQUERY_RESEARCH") != "1":
        raise HTTPException(404, "research_only")
    response.headers["Cache-Control"] = "private, no-store"
    store = "safmr" if query.postal_code else "fmr"
    try:
        receipt, rows = rentals.edition(store)
    except InvalidAction:
        raise HTTPException(503, "standard_unavailable") from None
    return dict(
        edition=receipt["path"].split("/")[0],
        proxy=query.postal_code in receipt.get("proxy_only", []),
        items=[
            {k: r[k] for k in ("year", "effective", "end", "release", "revision", "rents")}
            for r in rows
            if r.get("zip") == query.postal_code
        ],
    )


def render(q: MetricQuery, counts: research_metrics.Counts) -> MetricResult:
    from backend.app.services.research_status import datasets

    return research_metrics.project(q, counts, datasets())


@router.get("/metrics", response_model=MetricResult)
async def metrics(
    request: Request, response: Response, db: DB, query: Annotated[MetricQuery, Query()]
) -> MetricResult:
    if os.getenv("CITYQUERY_RESEARCH") != "1":
        raise HTTPException(404, "research_only")
    response.headers["Cache-Control"] = "private, no-store"
    response.headers["Cross-Origin-Resource-Policy"] = "same-origin"
    counts = {}
    if query.metric in WITH_REQUESTS:
        counts = await read(request, db, lambda c: research_metrics.daily_requests(c, query))
    try:
        return await run_in_threadpool(render, query, counts)
    except (InvalidAction, Unverified, KeyError, OSError, sqlite3.Error, ValueError):
        raise HTTPException(503, "metric_edition_unavailable") from None
