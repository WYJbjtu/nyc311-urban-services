"""Typed rental operations. Market values stay in the local renderer, not the planner."""

import hashlib
import json
import re
from datetime import date, timedelta
from decimal import Decimal
from functools import lru_cache
from pathlib import Path
from typing import Annotated, Literal, Self

from pydantic import Field, StrictFloat, StrictInt, model_validator

from backend.app.ai import rent_geo
from backend.app.ai.geography import PublicArea
from backend.app.ai.semantic import InvalidAction
from backend.app.db.edition import reference_pointer
from backend.app.local_paths import DATA
from backend.app.schemas.geography import BOROUGHS, DISTRICTS
from backend.app.schemas.query import Parameters

ROOT = DATA / "ai"
Month = Annotated[str, Field(pattern=r"^20\d\d-(?:0[1-9]|1[012])$")]
Money = Annotated[StrictFloat, Field(gt=0, le=1_000_000, allow_inf_nan=False)]
Metric = Literal["asking", "inventory", "safmr", "zori", "split"]
ATTRIBUTION = "Data Provided by Zillow Group."
DEFINITIONS = {
    "asking": "StreetEasy median asking rent of listings available in the month (USD/month); "
    "not leases. Inventory = listings; discount_pct = % with a rent cut.",
    "inventory": "StreetEasy rental listings available at any point in the month, not units "
    "available now. discount_pct = % with a rent cut.",
    "zori": "Zillow Research ZORI: smoothed, rental-stock weighted repeat-rent index for all "
    "homes including multifamily (USD/month), not a median or apartment quote.",
    "safmr": "HUD Small Area Fair Market Rent: annual ZIP and bedroom gross rent benchmark "
    "(USD/month, including tenant-paid utilities), not asking rent, entitlement or a PHA "
    "payment standard.",
    "split": "Hypothetical equal shares of a supplied monthly rent in USD, excluding "
    "unprovided costs. No market observation.",
}


class Rental(Parameters):
    metric: Metric = "asking"
    level: Literal["auto", "city", "borough", "neighborhood", "zip"] = "auto"
    boroughs: list[Literal[*BOROUGHS]] = []
    districts: list[StrictInt] = []
    zips: list[Annotated[str, Field(pattern=r"^\d{5}$")]] = []
    bedrooms: list[Annotated[StrictInt, Field(ge=0, le=4)]] = []
    years: list[Literal[2025, 2026, 2027]] = []
    as_of: str | None = None
    start: Month | None = None
    end: Month | None = None
    months: StrictInt | None = Field(None, ge=1, le=120)
    order: Literal["low", "high"] | None = None
    limit: StrictInt | None = Field(None, ge=1, le=60)
    budget: Money | None = None
    people: StrictInt | None = Field(None, ge=1, le=100)
    rent: Money | None = None

    @model_validator(mode="after")
    def compatible(self) -> Self:
        for xs in (self.boroughs, self.districts, self.zips, self.bedrooms, self.years):
            if len(xs) != len(set(xs)):
                raise ValueError("Duplicate rental selector")
        if any(d not in DISTRICTS for d in self.districts):
            raise ValueError("Unknown district")
        if self.as_of and date.fromisoformat(self.as_of).isoformat() != self.as_of:
            raise ValueError("Use YYYY-MM-DD")
        if self.metric == "split":
            if not (self.people and self.rent) or set(self.model_dump(exclude_defaults=True)) - {
                "metric",
                "people",
                "rent",
                "budget",
            }:
                raise ValueError("Split needs only rent, people and optional budget")
            return self
        if self.rent is not None or self.metric == "inventory" and (self.budget or self.people):
            raise ValueError("Not a rent calculation")
        if self.metric == "safmr":
            if (
                self.start
                or self.end
                or self.months
                or self.order
                or self.limit
                or self.level not in {"auto", "zip"}
                or self.years
                and self.as_of
            ):
                raise ValueError("SAFMR needs ZIP and fiscal years or as_of only")
        elif self.years or self.as_of:
            raise ValueError("Fiscal years apply only to SAFMR")
        if self.metric == "zori" and (self.bedrooms or self.level == "neighborhood"):
            raise ValueError("ZORI is all homes by ZIP, borough or city")
        if self.metric in {"asking", "inventory"} and (
            self.zips or self.level == "zip" or any(b > 2 for b in self.bedrooms)
        ):
            raise ValueError("StreetEasy: city, borough or neighborhood; all, studio, 1 or 2 BR")
        if self.zips and (self.level not in {"zip", "auto"} or self.districts or self.boroughs):
            raise ValueError("Use explicit ZIPs alone")
        if self.level == "city" and (self.boroughs or self.districts):
            raise ValueError("Use city alone")
        if self.start and self.end and self.start > self.end or self.start and self.months:
            raise ValueError("Use start and end or months and end")
        if self.limit and not self.order:
            raise ValueError("Limit requires order low or high")
        if self.order and (
            self.start != self.end
            and self.start
            or (self.months or 1) > 1
            or len(self.bedrooms) > 1
        ):
            raise ValueError("Rank a single month and bedroom category")
        return self


class RentalRow(Parameters):
    label: str
    region_id: str
    borough: str | None = None
    place: str | None = None
    period: str
    bedrooms: int | None = None
    effective: str | None = None
    end: str | None = None
    release: str | None = None
    revision: str | None = None
    metrics: dict[str, float | None]


class RentalResult(Parameters):
    id: str
    query: Rental
    edition_sha256: str | None = None
    observed_at: str | None = None
    definition: str
    attribution: str
    notes: list[str] = []
    rows: list[RentalRow] = []

    @property
    def private(self) -> bool:
        return self.query.metric in {"asking", "inventory", "zori"}

    @property
    def available(self) -> bool:
        return any(r.metrics.get(self.query.metric) is not None for r in self.rows)

    def public(self) -> dict:
        # No provider records, region names, values, derived orders or generated text
        # to third parties. The assistant can still select a different *operation*.
        return {
            "id": self.id,
            "action": self.query.model_dump(exclude_defaults=True),
            "metric": self.query.metric,
            "status": "rendered_locally" if self.private or self.available else "unavailable",
        }


@lru_cache(maxsize=4)
def _verified(path: Path, digest: str, stamp: tuple[int, int, int]) -> list[dict]:
    raw = path.read_bytes()
    if hashlib.sha256(raw).hexdigest() != digest:
        raise ValueError("Unverified rental data")
    return json.loads(raw)


def edition(store: str) -> tuple[dict, list[dict]]:
    try:
        name = {"market": "market", "safmr": "nyc", "fmr": "metro-rents"}[store]
        folder = ROOT / store
        receipt = json.loads(reference_pointer(folder / "accepted.json"))
        if not re.fullmatch(r"\d{8}T\d{6}Z/" + name + r"\.json", receipt["path"]):
            raise ValueError
        path = folder / receipt["path"]
        manifest = path.with_name("manifest.json")
        if (
            folder / receipt["manifest"] != manifest
            or path.resolve() != path
            or manifest.is_symlink()
        ):
            raise ValueError
        meta = manifest.read_bytes()
        if (
            hashlib.sha256(meta).hexdigest() != receipt["manifest_sha256"]
            or json.loads(meta)["sha256"] != receipt["sha256"]
        ):
            raise ValueError
        if store == "safmr":
            receipt["proxy_only"] = json.loads(meta)["coverage"]["zcta_proxy_only"]
        s = path.stat()
        return receipt, _verified(path, receipt["sha256"], (s.st_ino, s.st_ctime_ns, s.st_size))
    except (OSError, KeyError, TypeError, ValueError):
        raise InvalidAction(
            "Rental edition unavailable or unverified. Try independent evidence."
        ) from None


def shift(month: str, delta: int) -> str:
    year, index = divmod(int(month[:4]) * 12 + int(month[5:]) - 1 + delta, 12)
    return f"{year:04}-{index + 1:02}"


def metro_fmr() -> list[dict]:
    """Annual New York HUD Metro FMR Area standards; not a ZIP or NYC estimate."""
    return [{**r, "rents": list(r["rents"])} for r in edition("fmr")[1]]


def _month_end(month: str) -> str:
    return (date.fromisoformat(shift(month, 1) + "-01") - timedelta(days=1)).isoformat()


def research_status() -> list[dict]:
    """Local catalogue only; never part of RentalResult.public() or a bulk export."""
    market, rows = edition("market")
    manifest = json.loads((ROOT / "market" / market["manifest"]).read_bytes())
    statuses = []
    checks = ROOT / "market" / "checks"
    latest = max(checks.glob("*.json"), default=None)
    checked = json.loads(latest.read_bytes()) if latest else {}
    verified = checked.get("verified", {})
    refreshed = checked.get("completed_at", checked.get("checked"))
    for name in ("streeteasy", "zori"):
        series = [r for r in rows if (r["metric"] == "zori") == (name == "zori")]
        months = sorted({m for r in series for m in r["values"]})
        available = {m for r in series for m, v in r["values"].items() if v is not None}
        files = [f for f in manifest["files"] if f["file"].endswith(".csv") == (name == "zori")]
        count = sum(v is not None for r in series for v in r["values"].values())
        missing = sum(len(r["values"]) for r in series) - count
        # City and the five boroughs are direct provider rows; do not extend this
        # completeness claim to ZIP/neighborhood series with unpublished cells.
        main = [r for r in series if r["level"] in {"city", "borough"}]
        complete = None
        for m in months:
            if any(r["values"].get(m) is None for r in main):
                break
            complete = _month_end(m)
        statuses.append(
            {
                "id": name,
                "edition": manifest["edition"],
                "first": min(available) + "-01",
                "last": _month_end(max(available)),
                "complete_through": complete,
                "published": None,
                "acquired": max(f["observed_at"] for f in files),
                "last_modified": max(f["last_modified"] for f in files),
                "last_refresh": refreshed
                if verified.get("market") == manifest["edition"]
                else max(f["observed_at"] for f in files),
                "count": count,
                "metrics": sorted({r["metric"] for r in series}),
                "geographies": sorted({r["level"] for r in series}),
                "missing": sorted(set(months) - available),
                "missing_cells": missing,
                "notes": [
                    manifest["attribution"]
                    if name == "streeteasy"
                    else "Zillow Research · " + ATTRIBUTION,
                    "Monthly · local display only; no export or model disclosure.",
                    f"City and borough coverage only. {missing} blanks, not imputed as zero.",
                ],
            }
        )
    hud, standards = edition("safmr")
    years = {r["year"] for r in standards}
    status = {
        "id": "hud",
        "edition": hud["path"].split("/")[0],
        "first": min(r["effective"] for r in standards),
        "last": max(r["end"] for r in standards),
        "complete_through": max(r["end"] for r in standards),
        "published": max(r["release"] for r in standards),
        "acquired": hud["observed_at"],
        "last_refresh": refreshed
        if verified.get("safmr") == hud["path"].split("/")[0]
        and checked.get("hud", {}).get("safmr") == "FY2026 unchanged"
        else hud["observed_at"],
        "count": sum(v is not None for r in standards for v in r["rents"]),
        "metrics": ["safmr"],
        "geographies": ["zip"],
        "missing": [f"FY{y}" for y in range(2025, 2028) if y not in years],
        "notes": [
            "HUD PD&R · annual ZIP SAFMR gross rent standard. Dates show validity, not sales.",
            f"{len(hud['proxy_only'])} codes based on ZCTA overlap only. No carry-forward.",
        ],
    }
    if (ROOT / "fmr" / "accepted.json").exists():
        pointer, fmr = edition("fmr")
        status["fmr"] = {
            "edition": pointer["path"].split("/")[0],
            "first": min(r["effective"] for r in fmr),
            "last": max(r["end"] for r in fmr),
            "published": max(r["release"] for r in fmr),
            "acquired": pointer["observed_at"],
            "count": sum(len(r["rents"]) for r in fmr),
            "missing": ["FY2025 original", "FY2027"],
        }
        status["notes"].append(
            "Separate NY HMFA FMR: FY2025 revised from April 28, FY2026; "
            "no FY2027 or original FY2025 detail."
        )
    return [*statuses, status]


def costs(q: Rental, value: float | None) -> dict[str, float | None]:
    if q.metric == "inventory":
        return {}
    result = {}
    if q.budget:
        result["budget"] = q.budget
    if value is None:
        return result
    x = Decimal(str(value))
    result["annual"] = float(x * 12)
    if q.budget:
        result["gap"] = float(x - Decimal(str(q.budget)))
    if q.people:
        share = x / q.people
        result.update(share=float(share), annual_share=float(share * 12))
        if q.budget:
            result["share_gap"] = float(share - Decimal(str(q.budget)))
    return result


def match_names(names: list[str], labels: set[str]) -> list[str]:
    """Whole name or whole compound component only, including hyphenated names."""
    result = []
    for index, name in enumerate(names):
        base = re.sub(r" \((?:East|West|North|South|Central)\)", "", name)
        # Longest first prevents treating e.g. an exact compound as two looser matches.
        for label in sorted(labels, key=lambda s: (-len(s), s)):
            pattern = rf"(?:^|-){re.escape(label)}(?=-|$)"
            m = re.search(pattern, base, re.I)
            if m:
                result.append((index, m.start(), label))
                base = base[: m.end() - len(label)] + "#" * len(label) + base[m.end() :]
    return list(dict.fromkeys(item[-1] for item in sorted(result)))


def contexts(
    q: Rental, places: list[PublicArea], zip_level: bool, rows: list[dict], notes: list[str]
) -> list[tuple[str | None, str, str | None]]:
    """Validated place/district to separate provider labels, never unioned statistics."""
    if q.zips:
        return [(None, z, None) for z in q.zips]
    result = []
    targets = [(p.name, p.borough, p) for p in places] or [
        (f"CD {d}", DISTRICTS[d][0], d) for d in q.districts
    ]
    for place, borough, target in targets:
        if isinstance(target, int):
            aliases = (
                rent_geo.district_candidates(target)
                if zip_level
                else rent_geo.district_ntas(target)
            )
            notes.append(f"{place}: area overlap context, not a postal or provider boundary.")
        else:
            aliases = rent_geo.candidates(target) if zip_level else rent_geo.nta_names(target)
            notes.append(place + ": " + rent_geo.method(target))
        if zip_level:
            names = aliases
        else:
            pool = {
                r["label"] for r in rows if r["level"] == "neighborhood" and r["borough"] == borough
            }
            names = (
                match_names([place], pool)
                if isinstance(target, PublicArea) and target.kind == "neighborhood"
                else []
            )
            if not names:
                names = match_names(aliases, pool)
            notes.append(
                place + " · DCP NTA → same-name market comparisons only: " + ", ".join(aliases)
            )
        if not names:
            notes.append(f"{place}: no verified local correspondence; try broader borough context.")
        result.extend((place, n, borough) for n in names)
    return result


def benchmark(q: Rental, result: RentalResult, places: list[PublicArea], rows: list[dict]) -> None:
    selected = contexts(q, places, True, rows, result.notes)
    if not selected:
        raise InvalidAction(
            "SAFMR needs a verified public place, district or public ZIP, not a borough median."
        )
    by_zip = {r["zip"] for r in rows}
    if not {z for _, z, _ in selected} & by_zip:
        raise InvalidAction(
            "No SAFMR ZIP match. Do not substitute a metro FMR or payment standard."
        )
    years = q.years or ([] if q.as_of else [max(r["year"] for r in rows)])
    for place, code, borough in selected:
        for fy in years or [None]:
            matches = [
                r
                for r in rows
                if r["zip"] == code
                and (r["effective"] <= q.as_of <= r["end"] if q.as_of else r["year"] == fy)
            ]
            if not matches:
                result.notes.append(
                    f"ZIP {code} · {q.as_of or fy}: no accepted HUD schedule. No carry-forward."
                )
                continue
            for r in sorted(matches, key=lambda a: a["effective"]):
                for br in q.bedrooms or range(5):
                    v = r["rents"][br]
                    result.rows.append(
                        RentalRow(
                            region_id="hud:METRO35620MM5600:" + code,
                            label="ZIP " + code,
                            place=place,
                            borough=borough,
                            period=f"FY{r['year']}",
                            bedrooms=br,
                            metrics={"safmr": v, **costs(q, v)},
                            **{k: r[k] for k in ("effective", "end", "release", "revision")},
                        )
                    )


def monthly(q: Rental, result: RentalResult, places: list[PublicArea], records: list[dict]) -> None:
    series = [r for r in records if r["metric"] == q.metric]
    level = q.level
    if level == "auto":
        level = (
            "zip"
            if q.zips
            else ("zip" if q.metric == "zori" else "neighborhood")
            if places or q.districts
            else "borough"
            if q.boroughs or q.order
            else "city"
        )
    pool = [r for r in series if r["level"] == level]
    targets = []
    parents = (
        [] if level == "city" else q.boroughs or list(dict.fromkeys(p.borough for p in places))
    )
    if level in {"zip", "neighborhood"} and (places or q.zips or q.districts):
        targets = contexts(q, places, level == "zip", pool, result.notes)
    else:
        targets = list(
            dict.fromkeys(
                (None, r["label"], r["borough"])
                for r in pool
                if not parents or r["borough"] in parents
            )
        )
    if not targets:
        raise InvalidAction(
            "No verified local match. Try ZIP ZORI for the place, "
            "or level borough as separate background."
        )
    index = {(r["borough"], r["label"], r["bedrooms"]): r for r in pool}
    zip_parents = {r["label"]: r["borough"] for r in pool} if level == "zip" else {}
    aux = {
        (r["region_id"], r["bedrooms"], r["metric"]): r["values"]
        for r in records
        if r["metric"] in {"inventory", "discount_pct"}
    }
    last = max(m for r in series for m, value in r["values"].items() if value is not None)
    end = q.end or last
    start = q.start or shift(end, 1 - (q.months or 1))
    if end < "2025-01" or start > last:
        raise InvalidAction(
            f"Outside reviewed monthly rental window 2025-01 to {last}. No carry-forward."
        )
    if start < "2025-01" or end > last:
        result.notes.append(
            f"Only observed months 2025-01 through {last} searched; requested interval clipped."
        )
    start, end = max(start, "2025-01"), min(end, last)
    months = []
    while start <= end:
        months.append(start)
        start = shift(start, 1)
    for place, label, borough in targets:
        for br in q.bedrooms or [None]:
            s = index.get((borough or zip_parents.get(label), label, br))
            if not s:
                result.notes.append(f"{label}: no matching {q.metric} series for this geography.")
                continue
            rid = s["region_id"]
            for m in months:
                v = s["values"].get(m)
                metrics = {q.metric: v, **costs(q, v)}
                if q.metric != "zori":
                    for key in ("inventory", "discount_pct"):
                        metrics[key] = aux[(rid, br, key)].get(m)
                for key, lag in (("mom", 1), ("yoy", 12)):
                    base = s["values"].get(shift(m, -lag))
                    change = v - base if v is not None and base is not None else None
                    metrics[key + "_delta"] = change
                    metrics[key + "_pct"] = (
                        100 * change / base if change is not None and base else None
                    )
                result.rows.append(
                    RentalRow(
                        label=("ZIP " if level == "zip" else "") + label,
                        region_id=rid,
                        place=place,
                        borough=s["borough"],
                        period=m,
                        bedrooms=br,
                        metrics=metrics,
                    )
                )
    if q.order:
        # Rank only comparable, published observations. Preserve ties at the cutoff.
        valid = [r for r in result.rows if r.metrics[q.metric] is not None]
        valid.sort(key=lambda r: r.metrics[q.metric], reverse=q.order == "high")
        n = q.limit or 10
        if len(valid) > n:
            boundary = valid[n - 1].metrics[q.metric]
            valid = valid[:n] + [r for r in valid[n:] if r.metrics[q.metric] == boundary]
        result.notes.append(
            f"{q.order} {n} including ties; excluded missing. Inventory can be very small."
        )
        result.rows = valid
    bases = {}
    for row in result.rows:
        group = (row.bedrooms, row.period) if len(months) == 1 else (row.bedrooms, row.region_id)
        current = row.metrics[q.metric]
        first = bases.setdefault(group, current)
        if first is not None and current is not None:
            row.metrics["vs_first"] = current - first
    result.notes.append(
        "vs_first: difference from first region per bedroom or, for series, first requested "
        "month per region and bedroom. Missing ≠ zero. No carry-forward."
    )


def panel(q: Rental, eid: str) -> RentalResult:
    source = {"safmr": "HUD PD&R", "split": "User scenario", "zori": ATTRIBUTION}.get(
        q.metric, "StreetEasy · " + ATTRIBUTION
    )
    return RentalResult(id=eid, query=q, definition=DEFINITIONS[q.metric], attribution=source)


def analyze(q: Rental, eid: str, places: list[PublicArea] | None = None) -> RentalResult:
    result = panel(q, eid)
    if q.metric == "split":
        metrics = costs(q, q.rent)
        metrics.update(split=metrics["share"], rent=q.rent)
        result.rows = [
            RentalRow(label="Equal split", region_id="scenario", period="scenario", metrics=metrics)
        ]
        return result
    receipt, records = edition("safmr" if q.metric == "safmr" else "market")
    result.edition_sha256 = receipt["sha256"]
    result.observed_at = receipt["observed_at"]
    if q.metric == "safmr":
        benchmark(q, result, places or [], records)
        proxy = sorted({r.label for r in result.rows if r.label[4:] in receipt["proxy_only"]})
        if proxy:
            result.notes.append(
                ", ".join(proxy) + ": NYC relevance based on ZCTA overlap only; "
                "postal coverage in NYC not established."
            )
    else:
        monthly(q, result, places or [], records)
    # A single monthly observation can appear beside several public commute
    # anchors. A wider time threshold must not invalidate the same budget query.
    # This exception is scoped to the local anchor join, never a time series,
    # unrestricted provider display or a change to the planner projection.
    anchor_context = (
        q.metric == "asking"
        and q.level in {"auto", "neighborhood"}
        and places
        and all(p.transit_stop for p in places)
        and len({r.period for r in result.rows}) == 1
        and all(r.place for r in result.rows)
    )
    if len(result.rows) > 240 and not anchor_context:
        raise InvalidAction(
            "Narrow the area, dates, bedroom categories or ranking for the display table."
        )
    return result
