"""ACS projections over a closed geography vocabulary, optionally linked to 311 and weather."""

import hashlib
import json
import math
import os
import sqlite3
from collections import defaultdict
from contextlib import closing
from datetime import date, timedelta
from pathlib import Path
from statistics import fmean
from typing import Literal, Self

from pydantic import Field, StrictBool, StrictInt, model_validator
from sqlalchemy import Connection

from backend.app.ai import acs_store, weather
from backend.app.ai.acs_metrics import GROUPS, MEASURES, Cells, Definition, Estimate, project
from backend.app.ai.acs_store import FINGERPRINT
from backend.app.ai.associations import FIT_NOTE, association
from backend.app.ai.catalog import METADATA, RESEARCH
from backend.app.ai.contracts import Dates
from backend.app.ai.datasets import WEATHER_COVERAGE, WEATHER_END, WEATHER_START, StationID, Study
from backend.app.ai.semantic import InvalidAction, Query, Unverified
from backend.app.ai.weather_stats import index
from backend.app.local_paths import DATA
from backend.app.schemas.geography import BOROUGHS, DISTRICTS
from backend.app.schemas.query import Parameters

STORE = DATA / "ai/acs/accepted.sqlite"
GEOIDS = {
    "NYC": "3651000",
    "BRONX": "36005",
    "BROOKLYN": "36047",
    "MANHATTAN": "36061",
    "QUEENS": "36081",
    "STATEN ISLAND": "36085",
}
Denominator = Literal["population", "housing_units", "occupied", "renter_occupied"]
Metric = Literal[*MEASURES]
Selection = Literal[*MEASURES, *GROUPS]
Vintage = Literal["acs1_2025", "acs5_2024"]
SURVEY = {"acs1_2025": "2025 one-year", "acs5_2024": "2020–2024 five-year"}
REQUEST_START, DEFAULT_END = METADATA["complete"]
REQUEST_END = RESEARCH["complete_through"] if RESEARCH else DEFAULT_END


class Exposure(Parameters):
    variable: Literal["TAVG", "TMIN", "TMAX", "PRCP"] = "TAVG"
    below: float | None = Field(None, strict=True, allow_inf_nan=False)
    at_least: float | None = Field(None, strict=True, allow_inf_nan=False)
    method: Literal["auto", "nearest", "mean", "idw", "grid"] = "auto"
    stations: list[StationID] = []

    def includes(self, value: float) -> bool:
        return (self.below is None or value < self.below) and (
            self.at_least is None or value >= self.at_least
        )


class Profile(Dates):
    vintage: Literal["auto", "acs1_2025", "acs5_2024"] = "auto"
    metrics: list[Selection] = []
    boroughs: list[Literal[*BOROUGHS]] = []
    districts: list[StrictInt] = []
    citywide: StrictBool = False
    denominator: Denominator | None = None
    scale: StrictInt = Field(1000, gt=0, le=1_000_000)
    categories: list[str] = []
    exclude: list[str] = []
    agencies: list[str] = []
    start: str = REQUEST_START
    end_inclusive: str = DEFAULT_END
    exposure: Exposure | None = None
    associate: Metric | None = None

    @property
    def dataset(self) -> Vintage:
        if self.vintage != "auto":
            return self.vintage
        if self.districts or os.environ.get("CITYQUERY_RESEARCH") != "1":
            return "acs5_2024"
        return "acs1_2025"

    @model_validator(mode="before")
    @classmethod
    def matched_defaults(cls, data: object) -> object:
        # Only an actual weather join calls for the intersection. Explicit windows
        # are never silently shortened; Study validates them against weather coverage.
        if isinstance(data, dict) and data.get("exposure") is not None:
            return {
                "start": max(WEATHER_START, REQUEST_START),
                "end_inclusive": min(
                    WEATHER_COVERAGE.get("scaled_through", WEATHER_END), DEFAULT_END
                ),
                **data,
            }
        return data

    @property
    def areas(self) -> list[str]:
        if self.citywide:
            return ["NYC"]
        return self.boroughs or list(BOROUGHS)

    @property
    def by_borough(self) -> bool:
        return not self.citywide

    @property
    def days(self) -> list[date]:
        first, last = date.fromisoformat(self.start), date.fromisoformat(self.end_inclusive)
        return [first + timedelta(days=i) for i in range((last - first).days + 1)]

    def requests(self) -> Query:
        return Query(
            start=self.start,
            end_inclusive=self.end_inclusive,
            categories=self.categories,
            exclude=self.exclude,
            agencies=self.agencies,
            boroughs=[] if self.citywide else self.areas,
            group_by=["day"] if self.citywide else ["borough", "day"],
        )

    def study(self) -> Study | Self:
        # Plain 311 rates do not depend on a station window or on the availability
        # of weather observations. Both panels expose requests() and days.
        if not self.exposure:
            return self
        e = self.exposure
        return Study(
            operation="association",
            variable=e.variable,
            method=e.method,
            stations=e.stations,
            start=self.start,
            end_inclusive=self.end_inclusive,
            boroughs=[] if self.citywide else self.areas,
            by_borough=self.by_borough,
            categories=self.categories,
            exclude=self.exclude,
            agencies=self.agencies,
        )

    @model_validator(mode="after")
    def valid(self) -> Self:
        Query(
            boroughs=self.boroughs,
            districts=self.districts,
            categories=self.categories,
            agencies=self.agencies,
            exclude=self.exclude,
        )
        if self.citywide and (self.boroughs or self.districts):
            raise ValueError("Choose citywide or selected areas")
        if self.districts and self.dataset == "acs1_2025":
            raise ValueError("No ACS one-year tracts; use ACS five-year for CDTA context")
        if (
            self.denominator
            and not REQUEST_START <= self.start <= self.end_inclusive <= REQUEST_END
        ):
            raise ValueError("Use complete 311 dates for normalized comparisons")
        if not self.denominator:
            if (
                not self.metrics
                or self.categories
                or self.agencies
                or self.exclude
                or self.exposure
                or self.associate
            ):
                raise ValueError("Give metrics alone or a denominator for linked profiles")
        elif self.districts:
            raise ValueError("CDTA context only; use boroughs for normalization")
        elif self.associate and len(self.areas) < 3:
            raise ValueError("Association needs at least three separate boroughs")
        if self.exposure:
            lo, hi = self.exposure.at_least, self.exposure.below
            if lo is not None and hi is not None and lo >= hi:
                raise ValueError("Use a nonempty weather interval")
            self.study()  # enforce the station and weather window only for weather joins
        return self

    def keys(self) -> list[str]:
        keys = [k for m in self.metrics for k in GROUPS.get(m, [m])]
        return list(dict.fromkeys([*keys, *(v for v in (self.denominator, self.associate) if v)]))


class AreaRow(Parameters):
    label: str
    borough: Literal[*BOROUGHS] | None = None
    geography: str
    metrics: Cells


class ProfileResult(Parameters):
    id: str
    edition_sha256: str
    vintage: Vintage = "acs5_2024"
    query: Profile
    definitions: dict[str, Definition] = {}
    rows: list[AreaRow] = []
    notes: list[str] = []
    baseline_id: str | None = None

    def public(self) -> dict:
        # No GEOIDs, tract records, coordinates, daily series or complaint geography below
        # the established disclosure boundary. Every row has exactly one statistical scope.
        comparison = {}
        if self.baseline_id:
            comparison = {
                "baseline": self.baseline_id,
                "meaning": "Current minus baseline. rate_delta is per scale, not %. "
                "change_pct is the relative change in both count and fixed-base rate. "
                "Rank 1 = highest level or largest signed delta; positive moves go up. "
                "delta_rank_move = raw_delta_rank minus rate_delta_rank (normalizing changes). "
                "raw_rank_move and rate_rank_move compare levels over time.",
                **change_leaders(self),
            }
        q = self.query
        rows = [
            {
                "row": f"{self.id}.{i}",
                "label": r.label,
                "geography": r.geography,
                **{k: round(v, 5) if isinstance(v, float) else v for k, v in r.metrics.items()},
            }
            for i, r in enumerate(self.rows, 1)
        ]
        projection = {"rows": rows}
        if (
            q.denominator
            and q.keys() == [q.denominator]
            and not q.exposure
            and not q.associate
            and len(rows) > 1
            and all(
                r.keys() == rows[0].keys() and r["geography"] == rows[0]["geography"] for r in rows
            )
        ):
            # Dense, homogeneous county panels share the same column names and geography.
            # Preserve IDs and original row positions; other profiles can have mixed scopes.
            columns = [k for k in rows[0] if k != "geography"]
            projection = {
                "columns": columns,
                "geography": rows[0]["geography"],
                "rank_rule": "Rank 1 highest. normalization_shift = raw_rank minus rate_rank.",
                "rows": [[r[k] for k in columns] for r in rows],
            }
        return {
            "id": self.id,
            "query": self.query.model_dump(
                exclude_defaults=True,
                exclude={"start", "end_inclusive", "scale", "categories"},
            ),
            **({"comparison": comparison} if comparison else {}),
            "dates_311": [self.query.start, self.query.end_inclusive]
            if self.query.denominator
            else None,
            "scale": self.query.scale if self.query.denominator else None,
            "numerator_311": (self.query.categories or "ALL request categories before exclusions")
            if self.query.denominator
            else None,
            "ACS": f"{SURVEY[self.vintage]} estimates; _moe is the margin at 90% confidence, "
            "never ±90%. Share units: percent, margins: percentage points. Null unavailable.",
            "notes": self.notes,
            **projection,
        }


def change_leaders(result: ProfileResult) -> dict:
    """Separate magnitude from direction. Cite actual row positions, including ties."""
    if len(result.rows) < 2:
        return {}
    out = {
        f"{name}_level_order_unchanged": all(
            r.metrics[f"{name}_rank_move"] == 0 for r in result.rows
        )
        for name in ("raw", "rate")
    }
    for key in ("raw_delta", "rate_delta", "delta_rank_move"):
        values = {f"{result.id}.{i}": r.metrics[key] for i, r in enumerate(result.rows, 1)}
        high, low = max(values.values()), min(values.values())
        magnitude = max(high, -low)
        if high > 0:
            out[f"largest_rise_{key}"] = [k for k, v in values.items() if v == high]
        if low < 0:
            out[f"largest_drop_{key}"] = [k for k, v in values.items() if v == low]
        if magnitude:
            out[f"largest_absolute_{key}"] = [k for k, v in values.items() if abs(v) == magnitude]
    return out


def matched_windows(before: Profile, after: Profile) -> bool:
    """Same calendar slice in another year, or adjacent equal-length periods."""
    a, b, c, d = map(
        date.fromisoformat, (before.start, before.end_inclusive, after.start, after.end_inclusive)
    )
    if b >= c:
        return False
    if c == b + timedelta(days=1) and b - a == d - c:
        return True
    # Compare the exclusive ends so February remains a calendar month in leap years.
    x, y = b + timedelta(days=1), d + timedelta(days=1)
    if (a.month, a.day) == (c.month, c.day) and (x.month, x.day) == (y.month, y.day):
        return c.year - a.year == y.year - x.year
    return (
        c == x
        and a.day == c.day == y.day == 1
        and (c.year - a.year) * 12 + c.month - a.month == (y.year - c.year) * 12 + y.month - c.month
    )


def align_comparisons(results: list[ProfileResult]) -> None:
    """Attach citeable changes only to unambiguous pairs in the current workspace.

    Join by geography, not by display order. Never compare a place with a sum of counties,
    mix denominator vintages, or treat weather-selected days as equal observation periods.
    """
    groups = defaultdict(list)
    for result in results:
        q = result.query
        if result.baseline_id:
            result.baseline_id = None
            for row in result.rows:
                for key in (
                    "raw_delta",
                    "rate_delta",
                    "change_pct",
                    "raw_rank_move",
                    "rate_rank_move",
                    "raw_delta_rank",
                    "rate_delta_rank",
                    "delta_rank_move",
                ):
                    row.metrics.pop(key, None)
        if not q.denominator or q.exposure or q.associate:
            continue
        if len(result.rows) != len(q.areas) or {r.label for r in result.rows} != set(q.areas):
            continue
        if any(
            r.borough != (None if q.citywide else r.label)
            or any(
                r.metrics.get(k) is None
                for k in (q.denominator, "count", "rate", "raw_rank", "rate_rank")
            )
            or r.metrics[q.denominator] <= 0
            for r in result.rows
        ):
            continue
        if len(result.rows) > 1:
            for row in result.rows:
                m = row.metrics
                m["normalization_shift"] = m["raw_rank"] - m["rate_rank"]
        identity = (
            result.edition_sha256,
            result.vintage,
            q.denominator,
            q.scale,
            tuple(sorted(q.areas)),
            tuple(sorted(q.categories)),
            tuple(sorted(q.exclude)),
            tuple(sorted(q.agencies)),
        )
        groups[identity].append(result)
    for group in groups.values():
        for later in group:
            matches = [p for p in group if matched_windows(p.query, later.query)]
            if len(matches) != 1:
                continue
            prior = matches[0]
            by_area = {row.label: row.metrics for row in prior.rows}
            key = later.query.denominator
            if any(r.metrics[key] != by_area[r.label][key] for r in later.rows):
                continue
            later.baseline_id = prior.id
            for row in later.rows:
                old, new = by_area[row.label], row.metrics
                delta = new["count"] - old["count"]
                new.update(
                    raw_delta=delta,
                    rate_delta=later.query.scale * delta / new[key],
                    change_pct=100 * delta / old["count"] if old["count"] else None,
                    raw_rank_move=old["raw_rank"] - new["raw_rank"],
                    rate_rank_move=old["rate_rank"] - new["rate_rank"],
                )
            for field in ("raw_delta", "rate_delta"):
                for row in later.rows:
                    row.metrics[field + "_rank"] = 1 + sum(
                        r.metrics[field] > row.metrics[field] for r in later.rows
                    )
            for row in later.rows:
                cells = row.metrics
                cells["delta_rank_move"] = cells["raw_delta_rank"] - cells["rate_delta_rank"]


def fingerprint() -> str:
    if not STORE.is_file():
        raise InvalidAction("No accepted ACS snapshot. Do not estimate missing values.")
    with STORE.open("rb") as file:
        digest = hashlib.file_digest(file, "sha256").hexdigest()
    manifest = json.loads(STORE.with_suffix(".json").read_bytes())
    if (
        digest != manifest.get("sqlite_sha256")
        or manifest.get("source_fingerprint") != FINGERPRINT
        or manifest.get("period") != ["2020-01-01", "2024-12-31"]
        or manifest.get("confidence") != 0.90
    ):
        raise Unverified
    return digest


def read_cells(db: sqlite3.Connection, ids: list[str], keys: list[str]) -> Cells:
    if not ids or len(ids) != len(set(ids)):
        raise Unverified
    variables = {v for key in keys if (m := MEASURES[key]) for v in m.ids(m.lines + m.base)}
    data: dict[str, dict[str, Estimate]] = {g: {} for g in ids}
    for geoid, variable, value, moe in db.execute(
        "SELECT geoid,variable,estimate,moe FROM estimates WHERE geoid IN ("
        + ",".join("?" for _ in ids)
        + ")",
        ids,
    ):
        if variable not in variables:
            continue
        if (
            geoid not in data
            or variable in data[geoid]
            or any(v is not None and (not math.isfinite(v) or v < 0) for v in (value, moe))
        ):
            raise Unverified
        data[geoid][variable] = value, moe
    if any(row.keys() != variables for row in data.values()):
        raise Unverified
    return project(data, keys)


def estimates(result: ProfileResult, db: sqlite3.Connection) -> None:
    q = result.query
    keys = q.keys()
    result.definitions = {k: MEASURES[k].definition() for k in keys}
    if result.vintage == "acs1_2025":
        for definition in result.definitions.values():
            definition.label = definition.label.replace("2024 dollars", "2025 dollars")
    areas = q.areas
    if q.districts:
        from backend.app.ai.acs_geography import cdta_for_district

        additive = [k for k in keys if not MEASURES[k].median]
        parents = list(dict.fromkeys(DISTRICTS[d][0] for d in q.districts))
        if additive:
            for code in q.districts:
                area = cdta_for_district(code)
                if not area:
                    result.notes.append(
                        "No corresponding CDTA estimate. Do not infer local values."
                    )
                    continue
                name, tracts = area
                result.rows.append(
                    AreaRow(
                        label=name,
                        geography="CDTA (approximate context only)",
                        metrics=read_cells(db, tracts, additive),
                    )
                )
            result.notes.append(
                "CDTA sums of whole tracts, not Community District boundaries, "
                "reported 311 districts or a radius. No district normalization."
            )
        keys = [k for k in keys if MEASURES[k].median] if result.rows else keys
        areas = parents if keys else []
        if areas:
            result.notes.append(
                "County context only; no local median is computed from tract medians."
            )
    for area in areas:
        city = area == "NYC"
        result.rows.append(
            AreaRow(
                label=area,
                borough=None if city else area,
                geography="New York city (place)" if city else "County / borough",
                metrics=read_cells(db, [GEOIDS[area]], keys),
            )
        )
    result.notes.append(
        f"ACS {SURVEY[result.vintage]} survey estimates, not counts. Published 90% MOEs; "
        "combined MOEs approximate (root sum of squares, subset formula or ratio fallback). "
        "Null means unavailable."
    )
    if "population" in keys and areas:
        result.notes.append(
            "Published city/county population is controlled (*****): no numeric MOE, "
            "not an exact headcount."
        )
    if "rent" in q.keys():
        result.notes.append(
            "Historical median gross rent, not asking rent, availability or a forecast."
        )


def counts(c: Connection, q: Profile) -> weather.Counts:
    if not q.denominator or q.districts:
        raise InvalidAction("Use matched city or borough denominators.")
    return weather.counts(c, q.study())


def selected_days(result: ProfileResult) -> dict[str, list[date]]:
    q = result.query
    study = q.study()
    if not (e := q.exposure):
        return {area: study.days for area in q.areas}
    # Exactly one daily series per area. Explicit station panels are scenarios,
    # not independent copies of the demographic or request observations.
    selection = Study(
        operation="summary",
        **study.model_dump(exclude={"operation", "categories", "agencies", "exclude"}),
    )
    panel = weather.analyze(selection, "panel", None)
    days = {}
    by_area = {r.label: r.metrics for r in result.rows}
    for series in panel.series:
        area = series.label.partition(" · ")[0]
        points = index(series)
        if area in days or area not in by_area or set(points) != set(study.days):
            raise Unverified
        values = {d: p.value for d, p in points.items() if p.value is not None}
        chosen = [d for d, v in values.items() if e.includes(v)]
        days[area] = chosen
        by_area[area].update(
            weather_days=len(values),
            selected_days=len(chosen),
            weather_mean=fmean(values[d] for d in chosen) if chosen else None,
        )
        result.notes.append(
            f"{area} · {e.variable} {series.method}: "
            + (", ".join(m.id for m in series.members) or "NOAA nClimGrid-Daily county estimate")
        )
    if set(days) != set(by_area):
        raise InvalidAction("Insufficient weather coverage. Change the selection or omit exposure.")
    result.notes.extend(panel.notes)
    result.notes.append(
        "Exposure uses valid nominal days only (at_least inclusive, below exclusive). "
        "weather_mean and count are over selected days. Compare rate_per_day when exposure "
        "lengths differ."
    )
    return days


def normalize(result: ProfileResult, totals: weather.Counts) -> None:
    q = result.query
    daysets = selected_days(result)
    allowed = {""} if q.citywide else set(daysets)
    valid_days = set(q.study().days)
    if any(
        k not in allowed or d not in valid_days or type(n) is not int or n < 0
        for (k, d), n in totals.items()
    ):
        raise Unverified
    if len(result.rows) != len(daysets) or {r.label for r in result.rows} != set(daysets):
        raise Unverified
    for row in result.rows:
        days = daysets[row.label]
        metrics = row.metrics
        base = metrics[q.denominator]
        if base is None or base <= 0:
            raise InvalidAction("Missing or nonpositive denominator; do not report a rate.")
        scope = "" if q.citywide else row.label
        count = sum(totals.get((scope, d), 0) for d in days) if days else None
        rate = q.scale * count / base if days else None
        metrics.update(count=count, rate=rate)
        if q.exposure:
            metrics["rate_per_day"] = rate / len(days) if days else None
    for field, rank in [("rate", "rate_rank"), ("count", "raw_rank")]:
        for row in result.rows:
            v = row.metrics[field]
            row.metrics[rank] = (
                None
                if v is None
                else 1
                + sum(r.metrics[field] is not None and r.metrics[field] > v for r in result.rows)
            )
    result.notes.append(
        f"{q.start}–{q.end_inclusive} · rate = selected 311 requests × {q.scale} / ACS "
        f"{SURVEY[result.vintage]} {q.denominator}. Fixed survey baseline for all request years; "
        "not annual, people, incidents or proportion of failing units. "
        "Borough rows omit unspecified borough requests; NYC totals include them. "
        "Baseline MOE shown; no propagated request-rate interval."
    )
    if q.associate:
        ykey = "rate_per_day" if q.exposure else "rate"
        summary = association([r.metrics for r in result.rows], q.associate, ykey)
        result.rows.append(
            AreaRow(label="Across boroughs", geography="Distinct boroughs", metrics=summary)
        )
        result.notes.append(f"{q.associate} vs {ykey}, one pair per borough. " + FIT_NOTE)


def snapshot(vintage: Vintage) -> tuple[Path, str]:
    if vintage == "acs5_2024":
        return STORE, fingerprint()
    try:
        path, manifest = acs_store.annual_snapshot()
        return path, manifest["sqlite_sha256"]
    except FileNotFoundError:
        raise InvalidAction("No accepted ACS 2025 one-year snapshot; try acs5_2024.") from None
    except (OSError, TypeError, KeyError, ValueError):
        raise Unverified from None


def analyze(q: Profile, aid: str, totals: weather.Counts | None) -> ProfileResult:
    if bool(q.denominator) != (totals is not None):
        raise Unverified
    path, digest = snapshot(q.dataset)
    result = ProfileResult(id=aid, query=q, vintage=q.dataset, edition_sha256=digest)
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=2)) as db:
        db.execute("BEGIN")
        estimates(result, db)
    if (path, digest) != snapshot(result.vintage):
        raise Unverified
    if totals is not None:
        normalize(result, totals)
    return result
