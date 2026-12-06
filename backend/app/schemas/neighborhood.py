"""Parameters and deliberately narrow local-review disclosure contracts."""

from datetime import time
from typing import Literal, Self

from pydantic import BaseModel, model_validator

from backend.app.schemas.query import Label, RegionWindow

Availability = Literal["complete", "partial", "unavailable"]


class AreaWindow(RegionWindow):
    borough: Label
    district: int

    @model_validator(mode="after")
    def calendar_dates(self) -> Self:
        if self.start.time() != time.min or self.end.time() != time.min:
            raise ValueError("Use source calendar days with an exclusive midnight end")
        return self


class Outline(BaseModel):
    type: Literal["Polygon", "MultiPolygon"]
    coordinates: list[list[list[float]]] | list[list[list[list[float]]]]


class Boundary(BaseModel):
    code: str
    name: str
    anchor: tuple[float, float]
    geometry: Outline


class Boundaries(BaseModel):
    items: list[Boundary]


class Marker(BaseModel):
    code: str
    count: int


class Coverage(BaseModel):
    availability: Availability
    district_total: int | None
    published: int | None
    not_located: int | None


class AreaMap(BaseModel):
    items: list[Marker]
    coverage: Coverage


class AreaDetail(Marker):
    name: str
    availability: Availability
    leading_problem: str | None
    closed_percent_band: int | None
    median_hours: float | None


class TractContext(BaseModel):
    items: list[Outline]
