"""Analytical populations are part of the contract, not silently ignored filters."""

import re
from datetime import date
from typing import Literal, Self

from pydantic import Field, field_validator, model_validator

from backend.app.schemas.geography import BOROUGHS, DISTRICTS
from backend.app.schemas.query import Parameters


class HistoryQuery(Parameters):
    kind: Literal["daily", "monthly", "yoy", "station", "bus", "profile", "reliability"]
    mode: Literal["bus", "subway", "sir", "lirr", "mnr"] | None = None
    start: date | None = None
    end: date | None = None
    station: str | None = Field(default=None, max_length=1024)
    route: str | None = Field(default=None, max_length=1024)
    borough: str | None = Field(default=None, max_length=20)
    district: int | None = None
    day: Literal["all", "weekday", "weekend"] = "all"
    hour: int | None = Field(default=None, ge=0, le=23)
    metric: Literal["cjtp", "wait", "travel", "journey", "otp", "incidents", "major"] | None = None
    period: Literal["peak", "offpeak"] | None = None
    limit: int = Field(default=100, ge=1, le=500)
    offset: int = Field(default=0, ge=0, le=2**31 - 1)

    @field_validator("start", "end", mode="before")
    @classmethod
    def calendar_date(cls, value: object) -> object:
        if (
            value is not None
            and type(value) is not date
            and not (isinstance(value, str) and re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", value))
        ):
            raise ValueError("Use YYYY-MM-DD observation dates")
        return value

    @field_validator("station", "route")
    @classmethod
    def identifiers(cls, value: str | None) -> str | None:
        if value is None:
            return None
        labels = [v.strip() for v in value.split(",")]
        if not all(re.fullmatch(r"[A-Za-z0-9. :+&()/_-]{1,80}", v) for v in labels):
            raise ValueError("Use comma-separated transit identifiers")
        return ",".join(dict.fromkeys(labels))

    @property
    def network(self) -> str:
        return self.mode or ("bus" if self.kind == "bus" else "subway")

    @property
    def indicator(self) -> str:
        if self.kind != "reliability":
            return "rides"
        return self.metric or ("cjtp" if self.network in ("subway", "bus") else "otp")

    @model_validator(mode="after")
    def population(self) -> Self:
        if self.start and self.end and self.start > self.end:
            raise ValueError("Start must not follow end")
        if self.borough:
            self.borough = self.borough.upper()
            if self.borough not in BOROUGHS:
                raise ValueError("Select an NYC borough")
        if self.district is not None and (
            self.district not in DISTRICTS
            or (self.borough and DISTRICTS[self.district][0] != self.borough)
        ):
            raise ValueError("Select a matching community district")
        hourly = self.kind in ("station", "bus", "profile")
        station = hourly and self.network in ("subway", "sir")
        bus = hourly and self.network == "bus"
        if hourly and not ((station and self.kind != "bus") or (bus and self.kind != "station")):
            raise ValueError("Hourly demand covers subway and SIR complexes or bus routes")
        if (self.station or self.borough or self.district) and not station:
            raise ValueError("Station and area filters require station-complex demand")
        if self.route and not (bus or self.kind == "reliability"):
            raise ValueError("Route filters require bus demand or line performance")
        if self.hour is not None and not hourly:
            raise ValueError("Select hourly demand for an hour filter")
        if self.kind == "reliability":
            if self.network == "bus" and self.indicator in ("otp", "major", "incidents"):
                raise ValueError("Select a bus passenger journey metric")
            if self.network not in ("subway", "bus") and self.indicator != "otp":
                raise ValueError("Only terminal on-time performance is available for this railway")
        elif self.metric:
            raise ValueError("A performance metric requires reliability")
        if self.period and self.indicator not in ("cjtp", "wait", "travel", "journey"):
            raise ValueError("Peak and off-peak apply to passenger journey metrics only")
        if (
            self.day != "all"
            and not hourly
            and not (
                self.network in ("subway", "sir")
                and self.indicator in ("otp", "incidents", "major")
            )
        ):
            raise ValueError("Day types are not published for this series")
        return self
