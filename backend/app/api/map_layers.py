"""Read-only, research-launcher-only atlas resources."""

import os
import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response

from backend.app.ai.semantic import InvalidAction, Unverified
from backend.app.api.reads import read
from backend.app.api.v1 import DB, NoQuery, unique_parameters
from backend.app.db.reader import QueryTimeout
from backend.app.schemas.map_layers import BoundaryQuery, MapLayer, MapQuery, TractQuery
from backend.app.services import map_layers


def research_only(response: Response) -> None:
    if os.getenv("CITYQUERY_RESEARCH") != "1":
        raise HTTPException(404, "research_only")
    response.headers["Cache-Control"] = "private, no-store"
    response.headers["Cross-Origin-Resource-Policy"] = "same-origin"


router = APIRouter(
    prefix="/api/v1/research/map", dependencies=[Depends(research_only), Depends(unique_parameters)]
)


@contextmanager
def checked() -> Iterator[None]:
    try:
        yield
    except map_layers.UnsupportedSelection:
        raise HTTPException(422, "outside_published_scope") from None
    except (InvalidAction, Unverified, KeyError, OSError, sqlite3.Error, ValueError, QueryTimeout):
        raise HTTPException(503, "map_edition_unavailable") from None


@router.get("", response_model_exclude_unset=True)
def layer(query: Annotated[MapQuery, Query()]) -> MapLayer:
    with checked():
        return map_layers.project(query)


@router.get("/categories")
def categories(_: NoQuery) -> dict[str, list[str]]:
    with checked():
        return {"categories": map_layers.categories()}


@router.get("/tracts")
async def tracts(request: Request, db: DB, query: Annotated[TractQuery, Query()]) -> dict:
    with checked():
        return await read(request, db, lambda c: map_layers.survey_tracts(c, query))


@router.get("/boundaries")
def boundaries(query: Annotated[BoundaryQuery, Query()], response: Response) -> dict:
    with checked():
        items = map_layers.boundaries(query.borough)
    response.headers["Cache-Control"] = "private, max-age=3600"
    return {"items": items}
