"""Public aggregate wire shapes. No geometry, publisher payload or incident locations."""

from pydantic import BaseModel


class Group(BaseModel):
    label: str | None
    secondary: str | None = None
    count: int
    district: int | None = None


class Stats(BaseModel):
    count: int
    closed: int
    eligible: int
    missing_close: int
    negative: int
    other_status: int
    over_year: int
    hours: float | None
    closed_percent: float | None


class Duration(Stats):
    label: str | None


class Region(Duration):
    district: int | None


class Regions(BaseModel):
    total: Stats
    items: list[Region]


class Groups(BaseModel):
    items: list[Group]


class Durations(BaseModel):
    items: list[Duration]


class Profile(BaseModel):
    problems: list[Group]
    agencies: list[Group]
    trends: list[Group]


class Options(BaseModel):
    statuses: list[str]
    channels: list[str]
    agencies: list[str]
