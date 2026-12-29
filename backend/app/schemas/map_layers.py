"""Narrow native-geography projections for the loopback research atlas."""

from typing import Annotated, Literal, Self

from pydantic import Field, FiniteFloat, model_validator

from backend.app.schemas.query import Parameters
from backend.app.schemas.research_metrics import STATIC, Borough, Day

HOUSING = {"violations", "buildings", "per_100_buildings"}
MARKET = {"asking", "zori"}


class MapQuery(Parameters):
    metric: Literal[
        "violations",
        "buildings",
        "per_100_buildings",
        "population",
        "units",
        "acs_rent",
        "asking",
        "zori",
        "temperature",
        "rain",
    ]
    level: Literal["borough", "district", "cdta", "station", "provider"]
    start: Day | None = None
    end: Day | None = None
    severity: Literal["A", "B", "C", "I"] | None = None
    category: Annotated[str, Field(min_length=1, max_length=90)] | None = None
    vintage: Literal["acs1_2025", "acs5_2024"] | None = None
    month: Annotated[str, Field(pattern=r"^20\d\d-(?:0[1-9]|1[012])$")] | None = None
    bedrooms: Annotated[int, Field(ge=0, le=2)] | None = None
    borough: Borough | None = None

    @model_validator(mode="after")
    def compatible(self) -> Self:
        if self.metric in STATIC:
            if not self.vintage or self.level not in {"borough", "cdta"}:
                raise ValueError("Select a survey edition and county or CDTA geography")
            if self.level == "cdta" and (self.vintage != "acs5_2024" or self.metric == "acs_rent"):
                raise ValueError("Only five-year whole-tract sums are available by CDTA")
        elif self.vintage:
            raise ValueError("Only survey estimates take an ACS edition")
        if self.metric in MARKET:
            if not self.month or self.level not in {"borough", "provider"}:
                raise ValueError("Choose a market month and borough or provider geography")
            if self.metric == "zori" and self.bedrooms is not None:
                raise ValueError("ZORI is an all-homes index")
        elif self.month or self.bedrooms is not None:
            raise ValueError("Month and bedroom selectors are for market observations")
        if bool(self.borough) != (self.level == "provider"):
            raise ValueError("Select one borough only for a local provider list")
        if self.metric in HOUSING:
            if self.level not in {"borough", "district"}:
                raise ValueError("Use issued boroughs or HPD inventory districts")
        elif self.severity or self.category:
            raise ValueError("Class and violation category are HPD filters")
        if self.metric in {"rain", "temperature"} and self.level != "station":
            raise ValueError("Use this endpoint for station points only")
        if self.metric in STATIC | MARKET:
            if self.start or self.end:
                raise ValueError("Do not pass daily dates for a survey or market month")
        elif not self.start or not self.end or not 0 <= (self.end - self.start).days < 731:
            raise ValueError("Use a date range up to 731 days inclusive")
        return self


class BoundaryQuery(Parameters):
    borough: Borough


class TractQuery(Parameters):
    cdta: str = Field(pattern=r"^[A-Z]{2}[0-9]{2}$")
    metric: Literal["population", "units"]


class MapRow(Parameters):
    code: str
    name: str
    borough: Borough | None
    value: int | FiniteFloat | None
    partial: bool = False
    n: int | None = None
    base: int | None = None
    moe: int | FiniteFloat | None = None
    lat: FiniteFloat | None = None
    lon: FiniteFloat | None = None


class MapLayer(Parameters):
    source: str
    unit: str
    notes: list[str] = []
    rows: list[MapRow] = Field(default_factory=list, max_length=240)
