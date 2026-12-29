"""Research-only public network and evidence. Edition maintenance is CLI-only."""

import sqlite3
import subprocess
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Query

from backend.app.api import transit_flows, transit_geo, transit_history, transit_live
from backend.app.api.map_layers import research_only
from backend.app.api.v1 import NoQuery, unique_parameters
from backend.app.schemas.query import Parameters
from backend.app.schemas.transit import CommuteRequest, JourneyRequest
from backend.app.services import transit, transit_store

router = APIRouter(
    prefix="/api/v1/transit", dependencies=[Depends(research_only), Depends(unique_parameters)]
)
router.include_router(transit_geo.router)
router.include_router(transit_history.router)
router.include_router(transit_live.router)
router.include_router(transit_flows.router)


@router.get("/status")
def status(_: NoQuery) -> dict:
    try:
        return transit_store.status()
    except (ValueError, OSError):
        raise HTTPException(503, "Transit edition unavailable") from None


def _plan(query: JourneyRequest | CommuteRequest) -> dict:
    try:
        return transit.plan(query)
    except ValueError as exc:
        if str(exc).startswith("No verified transit edition"):
            raise HTTPException(503, "Transit edition unavailable") from None
        raise HTTPException(422, str(exc)) from None
    except (OSError, sqlite3.Error, subprocess.SubprocessError):
        raise HTTPException(503, "Could not complete this timetable search") from None


@router.post("/journey")
def journey(query: JourneyRequest, _: Annotated[Parameters, Query()]) -> dict:
    return _plan(query)


@router.post("/compare")
def compare(query: CommuteRequest, _: Annotated[Parameters, Query()]) -> dict:
    return _plan(query)
