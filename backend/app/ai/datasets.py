"""Reviewed dataset contracts. Planners choose typed operations, never physical relations."""

from datetime import date, timedelta
from typing import Annotated, Literal, Self

from pydantic import Field, StrictBool, StrictInt, model_validator

from backend.app.ai.acs_metrics import PROFILE_CATALOG
from backend.app.ai.catalog import METADATA
from backend.app.ai.contracts import Dates
from backend.app.ai.housing_catalog import CATALOG as HPD_CATALOG
from backend.app.ai.semantic import Query
from backend.app.ai.weather_store import catalog_window
from backend.app.schemas.geography import BOROUGHS
from backend.app.schemas.query import Parameters

VARIABLES = ("TMAX", "TMIN", "TAVG", "PRCP", "SNOW", "SNWD")
Variable = Literal[*VARIABLES]
StationID = Annotated[str, Field(pattern=r"^[A-Z0-9]{11}$")]
START, END = METADATA["complete"]
WEATHER_COVERAGE = catalog_window()
WEATHER_START, WEATHER_END = WEATHER_COVERAGE["window"]
LINK = (
    "Align created NYC wall date counts to one selected series per date and area, "
    "or separate station scenarios; NOAA nominal days need not end at local midnight."
)
# Public station *identities* from IEM NY_DCP, not a license to use their measurements.
EXCLUDED_SITES = {
    "BRONX": "NYSMBRON",
    "BROOKLYN": "NYSMBKLN",
    "STATEN ISLAND": "NYSMSTAT",
    "QUEENS": "NYSMQUEE",
    "MANHATTAN": "NYSMMANH",
}
DATASETS = {
    "transit": {
        "source": "Accepted local static GTFS schedules; America/New_York service calendar",
        "grain": "public place / stop / scheduled journey, independent of event windows",
        "operations": ["search", "nearby", "journey", "compare", "coverage"],
        "limits": "No real-time, historical performance or accessibility guarantees.",
    },
    "acs5_2024": PROFILE_CATALOG,
    "hpd": HPD_CATALOG,
    "nyc311": {
        **METADATA,
        "identity": "NYC Open Data erm2-nwe9",
        "grain": "request; release aggregates only",
        "missing": "zero only inside verified complete windows; missing closure excluded",
        "operations": ["queries", "contrasts", "calculations"],
        "relationships": {"ghcnd": LINK, "acs5_2024": PROFILE_CATALOG["relationships"]["nyc311"]},
        "limits": "Use ACS profiles for matched city or borough rates, not for reported "
        "districts. No annual or causal inference.",
    },
    "ghcnd": {
        "source": "NOAA GHCN-Daily; hourly NOAA CO-OPS and IEM NY_ASOS; NOAA nClimGrid-Daily",
        "excluded_sites": EXCLUDED_SITES,
        "access": "IEM documents NYS Mesonet stations above; observations excluded due to "
        "research/redistribution terms, not because the station is absent. No external access.",
        "place": "NYC and separate external references within 30 km of its boundary",
        **WEATHER_COVERAGE,
        "grain": "station × nominal day × variable or county × day × variable (grid)",
        "dimensions": ["station", "borough or external", "day", "week", "variable"],
        "metrics": {k: "°C" if k.startswith("T") else "mm" for k in VARIABLES},
        "missing": "variable-specific; exclude QC failures, preserve gaps, trace as 0; "
        "TAVG includes labeled midpoints of daily extremes if missing",
        "operations": ["coverage", "summary", "compare", "association", "sensitivity"],
        "relationships": {"nyc311": LINK, "acs5_2024": PROFILE_CATALOG["relationships"]["ghcnd"]},
        "limits": "Station/proxy estimates are not area means; grids are modeled county "
        "averages, not station data; no heat-island inference.",
    },
}


class Study(Dates):
    """A weather projection with an optional pre-aggregated second source."""

    operation: Literal["coverage", "summary", "compare", "association", "sensitivity"]
    variable: Variable = "TAVG"
    start: str = WEATHER_START
    end_inclusive: str = WEATHER_COVERAGE.get("scaled_through", WEATHER_END)
    grain: Literal["day", "week"] = "day"
    boroughs: list[Literal[*BOROUGHS]] = []
    districts: list[StrictInt] = []
    by_borough: StrictBool = False
    categories: list[str] = []
    exclude: list[str] = []
    agencies: list[str] = []
    stations: list[StationID] = []
    include_external: StrictBool = False
    method: Literal["auto", "mean", "nearest", "idw", "separate", "grid"] = "auto"
    min_coverage: float = Field(0.8, ge=0, le=1, strict=True)
    lags: list[StrictInt] = Field(default=[0], min_length=1)
    bins: list[float] = []
    common_dates: StrictBool = True

    @property
    def linked(self) -> bool:
        return self.operation in {"association", "sensitivity"}

    @property
    def days(self) -> list[date]:
        a = date.fromisoformat(self.start)
        return [
            a + timedelta(days=i)
            for i in range((date.fromisoformat(self.end_inclusive) - a).days + 1)
        ]

    def requests(self) -> Query:
        return Query(
            start=self.start,
            end_inclusive=self.end_inclusive,
            categories=self.categories,
            exclude=self.exclude,
            agencies=self.agencies,
            boroughs=self.boroughs,
            districts=self.districts,
            group_by=["borough", "day"] if self.by_borough or len(self.boroughs) > 1 else ["day"],
        )

    @model_validator(mode="after")
    def valid(self) -> Self:
        self.requests()  # Reuse the pinned edition's vocabulary and geographic checks.
        if not WEATHER_START <= self.start <= self.end_inclusive <= WEATHER_END:
            raise ValueError("Outside weather window")
        if len(self.districts) > 1 or (self.districts and self.by_borough):
            raise ValueError("Use one district per study")
        if not self.linked and (
            self.categories or self.agencies or self.exclude or self.lags != [0] or self.bins
        ):
            raise ValueError("311 filters, bins and lags need association or sensitivity")
        if self.operation in {"compare", "sensitivity"} and self.method not in {"separate", "auto"}:
            raise ValueError("Compare stations separately")
        if any(len(set(xs)) != len(xs) for xs in (self.stations, self.lags, self.bins)):
            raise ValueError("Duplicate dimension or selection")
        if self.bins != sorted(self.bins) or any(not -150 <= v <= 1e5 for v in self.bins):
            raise ValueError("Use increasing finite bin boundaries")
        if any(abs(k) * (7 if self.grain == "week" else 1) >= len(self.days) for k in self.lags):
            raise ValueError("Lag outside selected window")
        return self


class Station(Parameters):
    id: StationID
    network: str = "NOAA GHCN-Daily"
    name: str
    lat: float = Field(ge=-90, le=90)
    lon: float = Field(ge=-180, le=180)
    borough: Literal[*BOROUGHS] | None
    distance_km: float = Field(ge=0, le=30.001)
    days: dict[Variable, int]
    derived: int = 0


class Member(Parameters):
    id: StationID
    distance_km: float | None = None


class Point(Parameters):
    date: str
    value: float | None
    count: int | None = None
    contributors: int
    derived: int
    # Membership is explicit even when the daily sample varies. Weekly points retain
    # union below; daily provenance remains available in the store.
    ids: list[StationID] = []


class Series(Parameters):
    label: str
    method: Literal["station", "proxy", "mean", "idw", "grid"]
    members: list[Member]
    # Compute from daily observations before calendar binning or common-date restrictions.
    period: dict[str, int | float | None] = Field(default_factory=dict, exclude=True)
    points: list[Point]
    # Keep valid observations on the timeline even if another comparison site is missing.
    fit_excluded_dates: list[str] = []


class Facts(Parameters):
    label: str
    series: int | None = None
    lag: int | None = None
    metrics: dict[str, float | int | None]


class StudyResult(Parameters):
    id: str
    edition_sha256: str | None = None
    distance_origin: (
        Literal["landmark", "district_centroid", "borough_centroid", "city_reference"] | None
    ) = None
    query: Study
    stations: list[Station]
    series: list[Series] = []
    rows: list[Facts] = []
    notes: list[str] = []

    def public(self) -> dict:
        """Positive projection: no point geometry, raw records or time series in prompts."""
        q = self.query
        return {
            "id": self.id,
            "query": q.model_dump(exclude_defaults=True),
            **(
                {
                    "complete_definition": "Every calendar day has usable data for this variable. "
                    "A _days column sums station-days, NOT days at each site."
                }
                if q.operation == "coverage"
                else {"min_coverage": q.min_coverage}
            ),
            "grain": q.grain,
            "distance_origin": self.distance_origin,
            "dates": [q.start, q.end_inclusive],
            "variable": q.variable,
            "notes": self.notes,
            "rows": [
                {"row": f"{self.id}.{n}", "label": r.label, "lag": r.lag, **r.metrics}
                for n, r in enumerate(self.rows, 1)
            ],
            "series": [
                {
                    "label": s.label,
                    "method": s.method,
                    "members_km": {m.id: m.distance_km for m in s.members},
                }
                for s in self.series
            ],
            "station_columns": ["id", "name", "borough", *VARIABLES, "derived TAVG", "source"],
            "station_days": [
                [
                    s.id,
                    s.name,
                    s.borough or "external",
                    *(s.days[k] for k in VARIABLES),
                    s.derived,
                    s.network,
                ]
                for s in self.stations
                if s.borough
                or q.stations
                or q.include_external
                or any(s.id == m.id for series in self.series for m in series.members)
            ],
        }
