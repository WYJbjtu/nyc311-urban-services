"""Allowlisted wire models. Keep PostgreSQL bigint IDs lossless for JavaScript."""

from datetime import datetime
from typing import Annotated, Literal

from pydantic import BaseModel, PlainSerializer

RequestID = Annotated[int, PlainSerializer(str, return_type=str, when_used="json")]


class Ready(BaseModel):
    database: Literal["reachable", "unavailable"]
    schema_state: Literal["available", "unavailable", "unknown"]
    dataset: Literal["loaded", "empty", "unknown"]


class VerifiedCoverage(BaseModel):
    status: Literal["verified", "unverified"]
    version: str | None = None
    complete_months: list[str] = []
    partial_months: list[str] = []


class Dataset(BaseModel):
    coverage: VerifiedCoverage = VerifiedCoverage(status="unverified")
    source_key: str
    dataset_url: str
    accepted_count: int
    min_created_at: datetime | None
    max_created_at: datetime | None
    latest_observed_at: datetime | None
    latest_ingested_at: datetime | None
    radius_search: Literal["unavailable_pending_crs_and_disclosure"] = (
        "unavailable_pending_crs_and_disclosure"
    )


class RequestSummary(BaseModel):
    detail_withheld: bool = False
    problem_detail: str | None = None
    district: int | None = None
    request_id: RequestID
    external_request_id: str
    agency_code: str | None
    agency_display_name: str | None
    category_label: str | None
    status: str | None
    created_at: datetime | None
    closed_at: datetime | None
    administrative_area: str | None
    submission_channel: str | None


class RequestDetail(RequestSummary):
    reported_agency_name: str | None
    resolution_action_updated_at: datetime | None


class SearchPage(BaseModel):
    items: list[RequestSummary]
    next_cursor: str | None


class Agency(BaseModel):
    agency_code: str
    display_name: str | None


class Category(BaseModel):
    category_label: str


class LookupPage[T](BaseModel):
    items: list[T]
    next_after: str | None


class Report[T](BaseModel):
    items: list[T]
    truncated: bool


class AgencyCategory(BaseModel):
    agency_code: str | None
    category_label: str | None
    request_count: int


class Closure(BaseModel):
    category_label: str | None
    all_requests: int
    closed_requests: int
    eligible_requests: int
    closed_missing_date: int
    closed_negative_duration: int
    other_or_missing_status: int
    closed_over_365_days: int
    median_close_hours: float | None


class ClosureReport(Report[Closure]):
    duration_basis: Literal["source_wall_clock_hours"] = "source_wall_clock_hours"


class Borough(BaseModel):
    administrative_area: str | None
    reported_board: str | None
    request_count: int


class Month(BaseModel):
    month: datetime
    request_count: int
    partial_window: bool
