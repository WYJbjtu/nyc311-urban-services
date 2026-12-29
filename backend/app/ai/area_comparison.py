"""Local-only joins for one verified commute plan. There is no public price projection.

Keep the routing order and every row, even when a contextual source is unavailable.
Only the local UI may rank these observations or decide which options meet a budget.
"""

import re
from datetime import date, timedelta
from decimal import Decimal
from typing import Annotated, Literal, Self

from pydantic import (
    BaseModel,
    Field,
    FiniteFloat,
    StrictBool,
    StrictInt,
    ValidationError,
    model_validator,
)
from sqlalchemy import Connection

from backend.app.ai import rent_geo, rentals, semantic, temporal
from backend.app.ai.geography import PublicArea
from backend.app.schemas.geography import BOROUGHS, DISTRICTS
from backend.app.schemas.map_layers import MapQuery
from backend.app.schemas.query import Parameters

Bedroom = Annotated[StrictInt, Field(ge=0, le=4)]
Indicator = Literal["noise", "heat_requests", "heat", "maintenance", "rent"]
NOISE = "Noise - Residential"
HEAT = "HEAT/HOT WATER"


class Criteria(Parameters):
    """User selectors only; a sparse revision can be merged before execution."""

    rent: StrictBool = False
    budget: rentals.Money | None = None
    bedrooms: list[Bedroom] = Field(default_factory=list, max_length=5)
    people: StrictInt = Field(1, ge=1, le=100)
    solo: StrictBool = False
    budget_basis: Literal["person", "household"] = "person"
    soft_budget: StrictBool = False
    soft_commute: StrictBool = False
    noise: StrictBool = False
    heat: StrictBool = False
    maintenance: StrictBool = False
    heat_requests: StrictBool = False
    order: Literal["time", "transfers", "budget", "noise", "heat", "maintenance"] = "time"
    start: str | None = None
    end: str | None = None
    month: rentals.Month | None = None
    # Accept archived requests, but it is neither a selector nor a planner option.
    map: StrictBool = Field(False, exclude=True, repr=False)

    def revise(self, prior: dict) -> dict:
        """Merge only explicitly supplied fields, including false, [], and null."""
        patch = self.model_dump(exclude_unset=True)
        data = {**prior, **patch}
        if patch.get("rent") is False:
            if patch.get("budget") is not None:
                raise semantic.InvalidAction("A budget requires local rent comparison.")
            data.update(budget=None, month=None)
        if data.get("budget") is None:
            data["soft_budget"] = False
        if data.get("people", 1) == 1:
            data["solo"] = False  # No additional studio scenario when already living alone.
        order = data.get("order")
        if order in {"budget", "noise", "heat", "maintenance"} and not data.get(order):
            # A withdrawn indicator cannot remain the hidden sort key.
            data["order"] = "time"
        return data

    @model_validator(mode="after")
    def validate_selectors(self) -> Self:
        if any(d is not None and not temporal.iso_day(d) for d in (self.start, self.end)):
            raise ValueError("Use YYYY-MM-DD for district indicators")
        if self.start and self.end and self.start > self.end:
            raise ValueError("Use an ordered period for district indicators")
        if len(set(self.bedrooms)) != len(self.bedrooms):
            raise ValueError("Duplicate bedroom category")
        if self.budget is not None and "rent" not in self.model_fields_set:
            self.rent = True
        return self


class Place(BaseModel):
    # Local projection of a resolved endpoint, never a model-provided point.
    id: str
    name: str
    lat: FiniteFloat
    lon: FiniteFloat
    mode: str
    borough: str | None = None
    district: int | None = None
    routes: list[str] = []


class Offer(Parameters):
    """One published benchmark or a missing cell, never an available apartment."""

    market: str | None = None
    bedrooms: int | None
    people: int
    asking: FiniteFloat | None = None
    share: FiniteFloat | None = None
    gap: FiniteFloat | None = None
    status: Literal["within", "over", "unknown", "unpriced"] = "unknown"


class Candidate(BaseModel):
    origin: Place
    area: str
    min: float | None
    median: float | None
    max: float | None
    transfers: int | None
    within: bool
    samples: list[float | None]
    routes: list[str]
    sample_walk_min: list[float | None]
    sample_wait_min: list[float | None]
    sample_transfers: list[int | None]
    sample_routes: list[list[str]]
    noise: int | None = None
    requests: int | None = None
    heat_requests: int | None = None
    heat: float | None = None
    maintenance: float | None = None
    offers: list[Offer] = Field(default_factory=list, repr=False)

    @property
    def district(self) -> int | None:
        d = self.origin.district
        if d in DISTRICTS and DISTRICTS[d][0] == self.origin.borough:
            return d
        return None


class Comparison(Parameters):
    criteria: Criteria
    destination: Place
    checked: int
    complete_samples: int
    start: str | None = None
    end: str | None = None
    month: str | None = None
    missing: list[Indicator] = Field(default_factory=list, repr=False)
    rows: list[Candidate]


def _residential_area(row: Candidate, origin: dict) -> str | None:
    p = row.origin
    if p.borough not in BOROUGHS or (p.district in DISTRICTS and row.district is None):
        return None
    # Discovery supplies the residential NTA. At an explicit stop the route
    # service's area field can just be a station name. Keep the anchor intact
    # and resolve its actual containing NTA before consulting market data.
    if origin.get("area"):
        return origin["area"]
    point = PublicArea(
        name=p.name, borough=p.borough, district=row.district, note="", anchor=(p.lon, p.lat)
    )
    names = rent_geo._contexts(point, "nta", containing_only=True)
    return names[0] if len(names) == 1 else None


def _asking(result: Comparison, plan: dict) -> None:
    q = result.criteria
    scenarios = [(size, q.people) for size in (q.bedrooms or [2 if q.people > 1 else None])]
    if q.solo and q.people > 1:
        scenarios.insert(0, (0, 1))
    # A missing, ambiguous or incompatible benchmark must not eliminate a public candidate.
    mapped = []
    for row, raw in zip(result.rows, plan["rows"], strict=True):
        row.offers = [Offer(bedrooms=b, people=p) for b, p in scenarios]
        if area := _residential_area(row, raw["origin"]):
            row.area = area
            mapped.append(row)
    if not result.month or not mapped:
        return
    _, records = rentals.edition("market")
    by_name: dict[tuple[str, str, int | None], dict | None] = {}
    for record in records:
        if record["metric"] != "asking" or record["level"] != "neighborhood":
            continue
        key = record["borough"], record["label"].casefold(), record["bedrooms"]
        by_name[key] = record if key not in by_name else None
    for row in mapped:
        # Same split-area normalization as Quick Analysis. No substring matching,
        # neighboring markets, borough fallback or inferred provider boundaries.
        name = re.sub(r" \((North|South|East|West|Central)\)", "", row.area).casefold()
        for offer in row.offers:
            record = by_name.get((row.origin.borough, name, offer.bedrooms))
            if not record:
                continue
            offer.market = record["label"]
            value = record["values"].get(result.month)
            if value is None:
                continue
            rent = Decimal(str(value))
            share = rent / offer.people
            offer.asking, offer.share = float(rent), float(share)
            offer.status = "unpriced"
            if q.budget is not None:
                # Compare before display rounding. In particular a 3-way split
                # must not be judged by multiplying a rounded share back up.
                divisor = offer.people if q.budget_basis == "person" else 1
                difference = rent - Decimal(str(q.budget)) * divisor
                offer.gap = float(difference / divisor)
                offer.status = "over" if difference > 0 else "within"


def _requests(result: Comparison, connection: Connection, districts: list[int]) -> None:
    q = result.criteria
    issues = {label.casefold() for label, use in [(NOISE, q.noise), (HEAT, q.heat_requests)] if use}
    # Preserve both case variants in the dictionary, never Non-Residential Heat.
    labels = [c for c in semantic.CATEGORIES if c.casefold() in issues]
    supported = {c.casefold() for c in labels}
    if not supported:
        return
    counts: dict[tuple[int, str], int] = {}
    for selected in ([], labels):
        query = semantic.Query(
            start=result.start,
            end_inclusive=result.end,
            districts=districts,
            group_by=["district", "category"] if selected else ["district"],
            categories=selected,
        )
        table = semantic.Table(id="districts", query=query)
        rows = semantic.collect(connection, query, table)
        if table.coverage != "complete":
            return
        for record in rows:
            district = int(record.labels[0])
            if (
                district not in districts
                or record.count is None
                or record.count < 0
                or (selected and record.labels[-1] not in selected)
            ):
                raise semantic.Unverified
            key = district, record.labels[-1].casefold() if selected else ""
            counts[key] = counts.get(key, 0) + record.count
    for candidate in result.rows:
        d = candidate.district
        if d is None or not (total := counts.get((d, ""))):
            continue
        # Zero is supported only within an observed district and covered period.
        noise = counts.get((d, NOISE.casefold()), 0)
        heat = counts.get((d, HEAT.casefold()), 0)
        if noise + heat > total:
            raise semantic.Unverified
        candidate.requests = total
        if NOISE.casefold() in supported:
            candidate.noise = noise
        if HEAT.casefold() in supported:
            candidate.heat_requests = heat


def _notices(result: Comparison, key: Indicator) -> None:
    from backend.app.services.map_layers import notices

    # Match the independent Quick workflow's official category, which also
    # covers boiler access. Do not substitute the narrower order-code subset.
    layer = notices(
        MapQuery(
            metric="per_100_buildings",
            level="district",
            category="HEAT AND HOT WATER" if key == "heat" else None,
            start=result.start,
            end=result.end,
        )
    )
    values = {(int(r.code), r.borough): r.value for r in layer.rows if not r.partial}
    for candidate in result.rows:
        setattr(candidate, key, values.get((candidate.district, candidate.origin.borough)))


def _districts(result: Comparison, connection: Connection, windows: dict) -> None:
    q = result.criteria
    selected = {"311": q.noise or q.heat_requests, "hpd": q.heat or q.maintenance}
    dates = {}
    for source, requested in selected.items():
        span = windows.get(source, {})
        first = span.get("scoped_from") or span.get("first")
        last = span.get("complete_through")
        if requested and first and last:
            dates[source] = (first, last)
    if not dates:
        return
    # 311 can be reconciled through a *day* mid-month. Use whole months by
    # default; explicit windows must fit each source without changing the ask.
    end = date.fromisoformat(min(last for _, last in dates.values()))
    if (end + timedelta(days=1)).day != 1:
        end = end.replace(day=1) - timedelta(days=1)
    result.end = q.end or end.isoformat()
    result.start = q.start or rentals.shift(result.end[:7], -11) + "-01"
    if result.start > result.end:
        result.start = result.end = None
        return
    districts = sorted({r.district for r in result.rows if r.district is not None})
    if not districts:
        return
    for source, (first, last) in dates.items():
        if not first <= result.start <= result.end <= last:
            continue
        if source == "311":
            try:
                _requests(result, connection, districts)
            except (semantic.InvalidAction, ValidationError):
                continue
        else:
            for metric in ("heat", "maintenance"):
                if getattr(q, metric):
                    try:
                        _notices(result, metric)
                    except (semantic.InvalidAction, ValueError, OSError):
                        continue


def analyze(plan: dict, criteria: Criteria, connection: Connection) -> Comparison:
    """Hydrate a trusted plan inside the verified read snapshot, not a model action."""
    result = Comparison(
        criteria=criteria,
        destination=plan["destination"],
        checked=plan["checked"],
        complete_samples=plan["complete_samples"],
        rows=plan["rows"],
    )
    if not result.rows:
        return result
    indicators = [
        k for k in ("noise", "heat_requests", "heat", "maintenance") if getattr(criteria, k)
    ]
    if not indicators and not criteria.rent:
        return result
    windows = temporal.source_windows()
    if indicators:
        _districts(result, connection, windows)
        for key in indicators:
            if not any(getattr(r, key) is not None for r in result.rows):
                result.missing.append(key)
    if criteria.rent:
        latest = windows.get("streeteasy", {}).get("complete_through")
        result.month = criteria.month or (latest[:7] if latest else None)
        try:
            _asking(result, plan)
        except semantic.InvalidAction:
            # Missing commercial edition: retain all other sources and the plan.
            pass
        if not any(o.asking is not None for r in result.rows for o in r.offers):
            result.missing.append("rent")
    return result
