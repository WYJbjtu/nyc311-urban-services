"""Bounded, borough-only projections for the local research workspaces."""

from datetime import date
from typing import Annotated, Literal, Self

from pydantic import BeforeValidator, Field, FiniteFloat, model_validator

from backend.app.schemas.geography import BOROUGHS
from backend.app.schemas.query import Label, Parameters

Metric = Literal[
    "requests",
    "per_person",
    "per_home",
    "violations",
    "class_c",
    "severity",
    "population",
    "units",
    "acs_rent",
    "asking",
    "zori",
    "temperature",
    "rain",
    "association",
]
Borough = Literal[*BOROUGHS]
STATIC = {"population", "units", "acs_rent"}
WITH_REQUESTS = {"requests", "per_person", "per_home", "association"}


def calendar_day(value: object) -> date:
    if isinstance(value, str):
        day = date.fromisoformat(value)
        if day.isoformat() == value:
            return day
    raise ValueError("Use a calendar date (YYYY-MM-DD)")


Day = Annotated[date, BeforeValidator(calendar_day)]


class MetricQuery(Parameters):
    metric: Metric
    start: Day
    end: Day
    survey: Literal["latest", "five_year"] = "latest"
    grain: Literal["borough", "week", "month", "quarter", "year"] = "borough"
    borough: Borough | None = None
    category: Label | None = None

    @property
    def areas(self) -> tuple[str, ...]:
        return (self.borough,) if self.borough else BOROUGHS

    @model_validator(mode="after")
    def scope(self) -> Self:
        if self.end < self.start or self.end.year == 9999:
            raise ValueError("Use a valid inclusive date range")
        if self.metric not in STATIC and (self.end - self.start).days >= 731:
            raise ValueError("Use an inclusive range of up to 731 days")
        if self.metric in STATIC and self.grain != "borough":
            raise ValueError("ACS estimates are survey snapshots, not monthly observations")
        if self.grain == "week" and (
            self.metric not in {"requests", "per_home", "per_person"} or not self.borough
        ):
            raise ValueError("Weekly series require one 311 borough")
        if self.survey == "five_year" and self.metric not in STATIC | {"per_home", "per_person"}:
            raise ValueError("No survey for this metric")
        if self.category is not None:
            from backend.app.ai.catalog import CATEGORIES

            if self.metric not in WITH_REQUESTS or self.category not in CATEGORIES:
                raise ValueError("Use a published category on a 311 measure")
        return self


class MetricRow(Parameters):
    area: Borough
    period: str
    series: str
    value: int | FiniteFloat | None
    base: int | None = None
    n: int | None = None
    moe: int | FiniteFloat | None = None
    partial: bool = False


class Correlation(Parameters):
    area: Borough
    n: int
    r: FiniteFloat | None


class MetricResult(Parameters):
    metric: Metric
    unit: str
    source: str
    notes: list[str] = []
    rows: list[MetricRow] = Field(default_factory=list, max_length=500)
    correlations: list[Correlation] = []
