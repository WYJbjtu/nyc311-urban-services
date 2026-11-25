"""Parameters and deliberately narrow local-review disclosure contracts."""

from datetime import timedelta
from typing import Literal, Self

from pydantic import BaseModel, model_validator

from backend.app.schemas.query import Label, RegionWindow


class AreaMonth(RegionWindow):
    borough: Label
    district: int

    @model_validator(mode="after")
    def one_month(self) -> Self:
        if (
            self.start.day != 1
            or self.start.time() != self.start.min.time()
            or self.end.day != 1
            or self.end.time() != self.start.time()
            or self.end - self.start > timedelta(days=31)
        ):
            raise ValueError("Choose one complete calendar month and all problems")
        return self


class Outline(BaseModel):
    type: Literal["Polygon", "MultiPolygon"]
    coordinates: list[list[list[float]]] | list[list[list[list[float]]]]


class Area(BaseModel):
    code: str
    name: str
    count: int
    anchor: tuple[float, float]
    geometry: Outline


class Coverage(BaseModel):
    district_total: int
    published: int
    not_located: int | None


class AreaMap(BaseModel):
    items: list[Area]
    coverage: Coverage


class AreaDetail(BaseModel):
    code: str
    name: str
    count: int
    leading_problem: str | None
    closed_percent_band: int | None
    median_hours: float | None


class TractContext(BaseModel):
    items: list[Outline]
