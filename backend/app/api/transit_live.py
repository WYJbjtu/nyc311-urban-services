"""On-demand service reports under the existing research-only transit router."""

import sqlite3
import zipfile
from typing import Annotated

from fastapi import APIRouter, HTTPException, Query, Response
from pydantic import Field

from backend.app.api.v1 import NoQuery
from backend.app.schemas.query import Parameters
from backend.app.services import transit_live

router = APIRouter()


class Selection(Parameters):
    station: str | None = Field(default=None, min_length=1, max_length=180)
    route: str | None = Field(default=None, min_length=1, max_length=120)
    refresh: bool = False


@router.get("/live/status")
def status(_: NoQuery, response: Response) -> dict:
    response.headers["Cache-Control"] = "no-store"
    return transit_live.status()


@router.get("/live")
def live(params: Annotated[Selection, Query()], response: Response) -> dict:
    response.headers["Cache-Control"] = "no-store"
    try:
        return transit_live.live(**params.model_dump())
    except transit_live.SelectionError as exc:
        raise HTTPException(422, str(exc)) from None
    except (ValueError, OSError, sqlite3.Error, zipfile.BadZipFile, KeyError):
        raise HTTPException(503, "Transit catalogue unavailable") from None
