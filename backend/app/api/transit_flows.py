"""Read-only station-pair profiles under the research transit router."""

import sqlite3
from typing import Annotated

import httpx
from fastapi import APIRouter, HTTPException, Query
from pydantic import Field

from backend.app.schemas.query import Parameters
from backend.app.services import transit_flows

router = APIRouter()
SubwayStation = Annotated[str, Field(pattern="^subway:[A-Za-z0-9]+$", max_length=48)]


class Pair(Parameters):
    origin: SubwayStation
    destination: SubwayStation
    month: str = Field(pattern="^[0-9]{4}-(0[1-9]|1[0-2])$")


@router.get("/flows")
def pair(params: Annotated[Pair, Query()]) -> dict:
    try:
        return transit_flows.flows(**params.model_dump())
    except transit_flows.InvalidSelection as exc:
        raise HTTPException(422, str(exc)) from None
    except transit_flows.Throttled:
        raise HTTPException(429, "flow_backoff") from None
    except (
        httpx.HTTPError,
        OSError,
        sqlite3.Error,
        ValueError,
        KeyError,
        TypeError,
        OverflowError,
    ):
        raise HTTPException(503, "flow_unavailable") from None
