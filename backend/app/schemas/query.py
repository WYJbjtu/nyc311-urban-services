"""Public query parameters; never infer a timezone or normalize source labels."""

import re
from datetime import datetime, timedelta
from typing import Annotated, Self

from pydantic import AfterValidator, BaseModel, BeforeValidator, ConfigDict, Field, model_validator

from backend.app.db.edition import research
from backend.app.schemas.geography import DISTRICTS

MAX_ID = 2**63 - 1


def wall_time(value: object) -> datetime:
    if not isinstance(value, str) or not re.fullmatch(
        r"[0-9]{4}-[0-9]{2}-[0-9]{2}(?:[T ][0-9]{2}:[0-9]{2}(?::[0-9]{2}(?:\.[0-9]{1,6})?)?)?",
        value,
    ):
        raise ValueError("Use an ISO date or floating timestamp without an offset")
    return datetime.fromisoformat(value)


def label(value: str) -> str:
    if not value.strip() or "\x00" in value:
        raise ValueError("Expected a nonblank source label without NUL")
    return value


Label = Annotated[str, Field(max_length=512), AfterValidator(label)]
WallTime = Annotated[datetime, BeforeValidator(wall_time)]
PageSize = Annotated[int, Field(ge=1, le=100)]


class Parameters(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Window(Parameters):
    start: WallTime
    end: WallTime

    @model_validator(mode="after")
    def bounded(self) -> Self:
        maximum = 731 if research() else 366
        if not timedelta(0) < self.end - self.start <= timedelta(days=maximum):
            raise ValueError(f"Require start < end and a window of at most {maximum} days")
        return self


class RegionWindow(Window):
    borough: Label | None = None
    district: int | None = None

    @model_validator(mode="after")
    def same_borough(self) -> Self:
        if self.district is not None and (
            self.district not in DISTRICTS or DISTRICTS[self.district][0] != self.borough
        ):
            raise ValueError("District requires its matching reported borough")
        return self


class FacetWindow(RegionWindow):
    agency_code: Label | None = None
    status: Label | None = None
    channel: Label | None = None


class Cohort(RegionWindow):
    category_label: Label | None = None


class Search(Cohort):
    agency_code: Label | None = None
    status: Label | None = None
    channel: Label | None = None
    limit: PageSize = 50
    cursor: Annotated[str, Field(min_length=1, max_length=512)] | None = None


class CategoryWindow(Window):
    category_label: Label | None = None


class BoroughWindow(CategoryWindow):
    borough: Label | None = None


class Lookup(Parameters):
    after: Label | None = None
    limit: PageSize = 100
