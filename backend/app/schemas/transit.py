"""Journey input contains only catalogue lookups, never coordinates or database keys."""

from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, StringConstraints

PlaceName = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=200)]
Vehicle = Literal["subway", "sir", "bus", "ferry", "lirr", "mnr"]


class Travel(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    destination: PlaceName
    date: str = Field(default="", pattern=r"^([0-9]{4}-[0-9]{2}-[0-9]{2})?$")
    time: str = Field(default="08:00", pattern=r"^([01][0-9]|2[0-3]):[0-5][0-9]$")
    modes: list[Vehicle] = Field(default_factory=list, max_length=6)
    preference: Literal["fastest", "fewer_transfers", "less_walking"] = "fastest"
    max_transfers: int = Field(default=3, ge=0, le=5)
    walk_m: int = Field(default=1000, ge=0, le=2500)


class JourneyRequest(Travel):
    origin: PlaceName
    typical: bool = False


class CommuteRequest(Travel):
    origins: list[PlaceName] = Field(default_factory=list, max_length=256)
    typical: bool = True
    borough: str = Field(default="", max_length=30)
    limit_min: int = Field(default=40, ge=1, le=240)
