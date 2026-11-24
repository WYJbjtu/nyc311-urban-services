"""Read-only NYC snapshot resources. All SQL runs inside a checked snapshot."""

from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException, Path, Query, Request, Response

from backend.app.db.reader import DatabaseUnavailable, Reader, SchemaUnavailable
from backend.app.schemas import responses as out
from backend.app.schemas.query import (
    MAX_ID,
    BoroughWindow,
    CategoryWindow,
    Lookup,
    Parameters,
    Search,
    Window,
)
from backend.app.services import cursors, queries


def unique_parameters(request: Request) -> None:
    if len(request.query_params.multi_items()) != len(request.query_params):
        raise HTTPException(422, "Repeated query parameter")


router = APIRouter(prefix="/api/v1", dependencies=[Depends(unique_parameters)])


def get_reader(request: Request) -> Reader:
    return request.app.state.reader


DB = Annotated[Reader, Depends(get_reader)]
NoQuery = Annotated[Parameters, Query()]


@router.get("/ready", response_model=out.Ready, responses={503: {"model": out.Ready}})
def readiness(response: Response, db: DB, _: NoQuery) -> out.Ready:
    try:
        with db.snapshot() as conn:
            loaded = conn.exec_driver_sql(
                "SELECT EXISTS(SELECT FROM service_requests)"
            ).scalar_one()
        return out.Ready(
            database="reachable", schema_state="available", dataset="loaded" if loaded else "empty"
        )
    except SchemaUnavailable:
        response.status_code = 503
        return out.Ready(database="reachable", schema_state="unavailable", dataset="unknown")
    except DatabaseUnavailable:
        response.status_code = 503
        return out.Ready(database="unavailable", schema_state="unknown", dataset="unknown")


@router.get("/dataset", response_model=out.Dataset)
def dataset(db: DB, _: NoQuery) -> Any:
    with db.snapshot() as conn:
        return conn.exec_driver_sql(queries.DATASET_SQL).mappings().one()


@router.get("/requests", response_model=out.SearchPage)
def requests(db: DB, query: Annotated[Search, Query()]) -> Any:
    try:
        anchor = cursors.decode(query)
    except cursors.InvalidCursor:
        raise HTTPException(422, "Invalid cursor for this search") from None
    with db.snapshot() as conn:
        return queries.search(conn, query, anchor)


@router.get("/requests/{request_id}", response_model=out.RequestDetail)
def detail(request_id: Annotated[int, Path(ge=1, le=MAX_ID)], db: DB, _: NoQuery) -> Any:
    with db.snapshot() as conn:
        row = conn.exec_driver_sql(queries.DETAIL_SQL, {"id": request_id}).mappings().one_or_none()
    if row is None:
        raise HTTPException(404, "Request not found")
    return row


@router.get("/agencies", response_model=out.LookupPage[out.Agency])
def agencies(db: DB, query: Annotated[Lookup, Query()]) -> Any:
    with db.snapshot() as conn:
        return queries.lookup(conn, "agencies", query)


@router.get("/categories", response_model=out.LookupPage[out.Category])
def categories(db: DB, query: Annotated[Lookup, Query()]) -> Any:
    with db.snapshot() as conn:
        return queries.lookup(conn, "categories", query)


@router.get("/analytics/agency-category", response_model=out.Report[out.AgencyCategory])
def agency_category(db: DB, query: Annotated[Window, Query()]) -> Any:
    with db.snapshot() as conn:
        return queries.analytics(conn, "q2_agency_category_counts", query)


@router.get("/analytics/closure-duration", response_model=out.ClosureReport)
def closure_duration(db: DB, query: Annotated[Window, Query()]) -> Any:
    with db.snapshot() as conn:
        return queries.analytics(conn, "q3_median_close_time", query)


@router.get("/analytics/boroughs", response_model=out.Report[out.Borough])
def boroughs(db: DB, query: Annotated[BoroughWindow, Query()]) -> Any:
    with db.snapshot() as conn:
        return queries.analytics(conn, "q4_borough_counts", query)


@router.get("/analytics/monthly-volume", response_model=out.Report[out.Month])
def monthly_volume(db: DB, query: Annotated[CategoryWindow, Query()]) -> Any:
    with db.snapshot() as conn:
        return queries.monthly(conn, query)
