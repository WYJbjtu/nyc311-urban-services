"""Mounted only on the separately launched local review origin."""

from typing import Annotated

from fastapi import APIRouter, Depends, Path, Query, Request

from backend.app.api.reads import read
from backend.app.api.v1 import DB, unique_parameters
from backend.app.schemas.neighborhood import (
    AreaDetail,
    AreaMap,
    AreaWindow,
    Boundaries,
    TractContext,
)
from backend.app.schemas.query import Parameters
from backend.app.services import neighborhood

router = APIRouter(prefix="/api/v1/neighborhood", dependencies=[Depends(unique_parameters)])
Window = Annotated[AreaWindow, Query()]


@router.get("/boundaries", response_model=Boundaries)
async def boundaries(request: Request, db: DB, query: Annotated[Parameters, Query()]) -> dict:
    return await read(request, db, neighborhood.boundaries)


@router.get("/areas", response_model=AreaMap)
async def areas(request: Request, db: DB, query: Window) -> dict:
    return await read(request, db, lambda c: neighborhood.areas(c, query))


@router.get("/areas/{code}", response_model=AreaDetail)
async def detail(
    code: Annotated[str, Path(pattern=r"^[A-Z]{2}[0-9]{4}$")],
    request: Request,
    db: DB,
    query: Window,
) -> dict:
    return await read(request, db, lambda c: neighborhood.detail(c, query, code))


@router.get("/tract-context", response_model=TractContext)
async def tracts(request: Request, db: DB, query: Window) -> dict:
    return await read(request, db, lambda c: neighborhood.context(c, query))
