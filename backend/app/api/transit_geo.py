"""Public, read-only atlas controls. Mounted under the research-only transit router."""

import gzip
import json
import math
import sqlite3
from collections.abc import Callable
from typing import Annotated, Literal, Self

from fastapi import APIRouter, HTTPException, Query, Request, Response
from pydantic import Field, model_validator

from backend.app.schemas.query import Parameters
from backend.app.services import transit_geo, transit_store

router = APIRouter()
Mode = Literal["", "bus", "subway", "sir", "mnr", "lirr", "ferry"]


class ServiceDay(Parameters):
    date: str = Field(default="", pattern=r"^([0-9]{4}-[0-9]{2}-[0-9]{2})?$")


class Station(ServiceDay):
    id: str = Field(min_length=1, max_length=180)


class Nearby(Station):
    radius: int = Field(default=800, ge=1, le=5000)
    mode: Mode = ""


class Network(ServiceDay):
    route: str = Field(default="", max_length=120)
    mode: Mode = ""


class Search(Network):
    q: str = Field(default="", max_length=180)
    mode: Mode | Literal["place"] = ""


class Viewport(Network):
    west: float = Field(ge=-77, le=-70)
    south: float = Field(ge=38, le=44)
    east: float = Field(ge=-77, le=-70)
    north: float = Field(ge=38, le=44)
    zoom: int = Field(ge=9, le=20)

    @model_validator(mode="after")
    def bounded(self) -> Self:
        def projected(lat: float) -> float:
            return math.degrees(math.asinh(math.tan(math.radians(lat))))

        scale = 256 * 2**self.zoom / 360
        if not (
            0 < (self.east - self.west) * scale <= 3200
            and 0 < (projected(self.north) - projected(self.south)) * scale <= 2400
        ):
            raise ValueError("Expected a bounded map viewport")
        return self


def _read(operation: Callable[..., dict], params: Parameters) -> dict:
    try:
        return operation(transit_store.active(), **params.model_dump())
    except ValueError as exc:
        if not str(exc).startswith("No verified transit edition"):
            raise HTTPException(422, str(exc)) from None
    except (OSError, sqlite3.Error, KeyError):
        pass
    raise HTTPException(503, "Transit catalogue unavailable")


@router.get("/search")
def search(params: Annotated[Search, Query()]) -> dict:
    return _read(transit_geo.search, params)


@router.get("/station")
def station(params: Annotated[Station, Query()]) -> dict:
    return _read(transit_geo.station, params)


@router.get("/nearby")
def nearby(params: Annotated[Nearby, Query()]) -> dict:
    return _read(transit_geo.nearby, params)


@router.get("/map")
def network(request: Request, params: Annotated[Viewport, Query()]) -> Response:
    data = json.dumps(_read(transit_geo.viewport, params), separators=(",", ":")).encode()
    headers = {"Vary": "Accept-Encoding"}
    if "gzip" in request.headers.get("accept-encoding", "").lower().replace(" ", "").split(","):
        data = gzip.compress(data, compresslevel=2, mtime=0)
        headers["Content-Encoding"] = "gzip"
    return Response(data, media_type="application/json", headers=headers)
