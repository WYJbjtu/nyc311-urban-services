"""Read-only historical series, under the existing research-only transit router."""

import sqlite3
from typing import Annotated

from fastapi import APIRouter, HTTPException, Query

from backend.app.api.v1 import NoQuery
from backend.app.schemas.transit_history import HistoryQuery
from backend.app.services import transit_history

router = APIRouter()


@router.get("/history/status")
def history_status(_: NoQuery) -> dict:
    return transit_history.status()


@router.get("/history")
def history(params: Annotated[HistoryQuery, Query()]) -> dict:
    try:
        return transit_history.analyze(**params.model_dump())
    except (OSError, sqlite3.Error, KeyError, ValueError):
        raise HTTPException(503, "Historical transportation coverage unavailable") from None
