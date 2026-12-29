"""Serve only same-origin public cartographic context for the research map."""

import gzip
import math
import sqlite3
from typing import Annotated, Self

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response
from pydantic import Field, model_validator

from backend.app.api.v1 import unique_parameters
from backend.app.db.edition import research
from backend.app.schemas.query import Parameters
from backend.app.services.basemap import viewport

router = APIRouter(prefix="/api/v1/research", dependencies=[Depends(unique_parameters)])


class Viewport(Parameters):
    west: float = Field(ge=-80, le=-68)
    south: float = Field(ge=36, le=46)
    east: float = Field(ge=-80, le=-68)
    north: float = Field(ge=36, le=46)
    zoom: int = Field(ge=11, le=19)

    @model_validator(mode="after")
    def bounded(self) -> Self:
        # Width and height in Web Mercator CSS pixels, independent of pixel density.
        def mercator(lat: float) -> float:
            return math.degrees(math.asinh(math.tan(math.radians(lat))))

        scale = 256 * 2**self.zoom / 360
        width = (self.east - self.west) * scale
        height = (mercator(self.north) - mercator(self.south)) * scale
        if not (0 < width <= 2800 and 0 < height <= 2200):
            raise ValueError("Expected a bounded map viewport")
        return self


class RegionalViewport(Viewport):
    zoom: int = Field(ge=7, le=10)


@router.get("/regional-basemap")
def regional_basemap(request: Request, query: Annotated[RegionalViewport, Query()]) -> Response:
    return _response(request, query)


@router.get("/basemap")
def basemap(request: Request, query: Annotated[Viewport, Query()]) -> Response:
    return _response(request, query)


def _response(request: Request, query: Viewport) -> Response:
    if not research():
        raise HTTPException(404, "research_only")
    try:
        content = viewport(**query.model_dump())
    except (OSError, KeyError, ValueError, sqlite3.Error):
        raise HTTPException(503, "basemap_unavailable") from None
    headers = {
        "Cache-Control": "private, max-age=3600",
        "Vary": "Accept-Encoding",
        "Cross-Origin-Resource-Policy": "same-origin",
    }
    if "gzip" in request.headers.get("accept-encoding", "").lower().replace(" ", "").split(","):
        headers["Content-Encoding"] = "gzip"
        content = gzip.compress(content, compresslevel=2, mtime=0)
    return Response(content, media_type="application/json", headers=headers)
