"""Local borough metrics, kept separate from model tools and public downloads."""

import sqlite3
from collections.abc import Iterator
from contextlib import closing, contextmanager
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from functools import lru_cache
from pathlib import Path
from statistics import fmean
from time import monotonic

from sqlalchemy import Connection

from backend.app.ai import acs_store, housing_store, profiles, rentals, weather
from backend.app.ai.acs_metrics import MEASURES, Cells
from backend.app.ai.semantic import Unverified
from backend.app.ai.weather_stats import corr
from backend.app.db.reader import QueryTimeout
from backend.app.schemas.geography import BOROUGHS
from backend.app.schemas.research_metrics import (
    STATIC,
    WITH_REQUESTS,
    Correlation,
    MetricQuery,
    MetricResult,
    MetricRow,
)
from backend.app.services.cohorts import predicate

DAY = timedelta(days=1)
ACS_KEYS = {
    "population": "population",
    "units": "housing_units",
    "acs_rent": "rent",
    "per_person": "population",
    "per_home": "housing_units",
}
UNITS = {
    "requests": "requests",
    "per_person": "requests per 1,000 residents",
    "per_home": "requests per 1,000 housing units",
    "violations": "violations",
    "class_c": "Class C violations",
    "severity": "violations",
    "population": "people",
    "units": "housing units",
    "acs_rent": "USD/month",
    "asking": "USD/month",
    "zori": "USD/month",
    "temperature": "°C",
    "rain": "mm",
    "association": "requests and °C",
}
Counts = dict[tuple[str, date], int]


@dataclass(frozen=True)
class Period:
    label: str
    start: date
    end: date
    partial: bool

    def days(self) -> Iterator[date]:
        for i in range((self.end - self.start).days + 1):
            yield self.start + i * DAY

    def months(self) -> Iterator[str]:
        first = self.start.replace(day=1)
        while first <= self.end:
            yield first.isoformat()[:7]
            first = (first + 32 * DAY).replace(day=1)


def periods(q: MetricQuery) -> list[Period]:
    if q.grain == "borough":
        return [Period(f"{q.start}/{q.end}", q.start, q.end, False)]
    if q.grain == "week":
        start = q.start - DAY * q.start.weekday()
        weeks = []
        while start <= q.end:
            last = start + DAY * 6
            weeks.append(
                Period(
                    start.isoformat(),
                    max(start, q.start),
                    min(last, q.end),
                    start < q.start or last > q.end,
                )
            )
            start += DAY * 7
        return weeks
    width = {"month": 1, "quarter": 3, "year": 12}[q.grain]
    start = q.start.replace(day=1, month=1 + (q.start.month - 1) // width * width)
    result = []
    while start <= q.end:
        year, month = divmod(start.month - 1 + width, 12)
        stop = date(start.year + year, month + 1, 1)
        label = start.isoformat()[:7] if width == 1 else f"{start.year}-Q{start.month // 3 + 1}"
        if width == 12:
            label = str(start.year)
        result.append(
            Period(
                label,
                max(start, q.start),
                min(stop - DAY, q.end),
                start < q.start or stop - DAY > q.end,
            )
        )
        start = stop
    return result


@contextmanager
def snapshot(path: Path) -> Iterator[sqlite3.Connection]:
    deadline = monotonic() + 10
    with closing(
        sqlite3.connect(path.as_uri() + "?mode=ro&immutable=1", uri=True, timeout=2)
    ) as db:
        db.set_progress_handler(lambda: int(monotonic() > deadline), 10000)
        db.execute("PRAGMA temp_store=MEMORY")
        try:
            yield db
        except sqlite3.OperationalError as exc:
            if exc.sqlite_errorcode == sqlite3.SQLITE_INTERRUPT:
                raise QueryTimeout from None
            raise


def daily_requests(c: Connection, q: MetricQuery) -> Counts:
    # Reuse the exact application cohort and half-open NYC wall-time predicate. A single
    # daily aggregate also serves the paired weather calculation; no facts leave the DB.
    p = dict(
        start=datetime.combine(q.start, time.min),
        end=datetime.combine(q.end + DAY, time.min),
        category_label=q.category,
        borough=q.borough,
    )
    where = predicate(p)
    params = {k: v for k, v in p.items() if v is not None}
    if not q.borough:
        areas = ",".join(f"%(b{i})s" for i in range(len(q.areas)))
        where += f" AND administrative_area IN ({areas})"
        params.update({f"b{i}": b for i, b in enumerate(q.areas)})
    sql = f"""SELECT administrative_area, cast(created_at AS DATE), count(*)
              FROM service_requests r WHERE {where} GROUP BY 1,2"""
    return {(area, day): n for area, day, n in c.exec_driver_sql(sql, params).all()}


def estimates(q: MetricQuery, result: MetricResult, annual: str | None) -> dict[str, Cells]:
    key = ACS_KEYS[q.metric]
    if annual:
        path, meta = acs_store.annual_snapshot()
        if meta["source_fingerprint"] != annual:
            raise Unverified
        vintage = f"ACS {meta['period'][1][:4]} one-year"
    else:
        profiles.fingerprint()
        path, meta = profiles.STORE, {"period": ["2020-01-01", "2024-12-31"]}
        vintage = "ACS 2020–2024 five-year"
        if q.survey == "latest":
            result.notes.append("The annual edition is unavailable. Using the five-year edition.")
    with snapshot(path) as db:
        cells = {b: profiles.read_cells(db, [profiles.GEOIDS[b]], [key]) for b in q.areas}
    result.source = "U.S. Census Bureau · " + vintage
    definition = MEASURES[key].definition()
    result.notes.append(
        f"{definition.source} · {definition.universe}. County estimates, 90% margins "
        "of error where published. These are not 2026 projections."
    )
    if q.metric in STATIC:
        if key == "rent":
            result.notes.append(
                "Median gross rent including applicable utilities, in survey-end "
                "year dollars; not asking rent."
            )
        for area, values in cells.items():
            result.rows.append(
                MetricRow(
                    area=area,
                    period="/".join(meta["period"]),
                    series=q.metric,
                    value=values[key],
                    moe=values.get(key + "_moe"),
                )
            )
    else:
        result.notes.append(
            "Rate = requests × 1,000 / the same fixed survey estimate in every period."
        )
    return cells


def reconciled(info: dict, stamp: str) -> bool:
    # Coverage may start before the first event, e.g. a holiday with no notices.
    start = info.get("scoped_from") or info.get("first")
    stop = info.get("complete_through")
    missing = info.get("missing", [])
    return bool(
        start
        and stop
        and start <= stamp <= stop
        and stamp not in missing
        and stamp[:7] not in missing
    )


def event_value(n: int, p: Period, info: dict) -> tuple[int | None, bool]:
    complete = all(reconciled(info, day.isoformat()) for day in p.days())
    return (n if n or complete else None), p.partial or not complete


@lru_cache(maxsize=16)
def notice_counts(
    path: Path, digest: str, start: date, end: date, borough: str | None
) -> dict[tuple[str, str, str], int]:
    # Key by verified immutable image AND exact day bounds. One small grouped result
    # serves counts, Class C and severity across all display grains, never individual rows.
    sql = """SELECT boroid,substr(novissueddate,1,7),class,count(*) FROM violations
             WHERE novissueddate BETWEEN ? AND ?"""
    params = [start.isoformat(), end.isoformat()]
    if borough:
        sql += " AND boroid=?"
        params.append(BOROUGHS.index(borough) + 1)
    with snapshot(path) as db:
        return {
            (BOROUGHS[i - 1], month, kind): n
            for i, month, kind, n in db.execute(sql + " GROUP BY 1,2,3", params)
        }


def notices(q: MetricQuery, result: MetricResult, info: dict) -> None:
    # Admission and integrity checks must run even on a cache hit.
    digest = housing_store.edition()["sqlite_sha256"]
    counts = notice_counts(housing_store.STORE, digest, q.start, q.end, q.borough)
    result.source = "NYC HPD · Housing Maintenance Code Violations"
    result.notes.extend(
        [
            "Notices by issuance date, including reissues and administrative obligations; "
            "not all are physical inspection findings or currently open.",
            "A non-hazardous · B hazardous · C immediately hazardous · I informational.",
        ]
    )
    for area in q.areas:
        for p in periods(q):
            by_class = {k: sum(counts.get((area, m, k), 0) for m in p.months()) for k in "ABCI"}
            total = sum(by_class.values())
            series = (
                by_class
                if q.metric == "severity"
                else {q.metric: by_class["C"] if q.metric == "class_c" else total}
            )
            # If the partial issue cohort is observed, an absent class in it counts
            # as zero observed, never as a claim about the remaining days.
            observed, partial = event_value(total, p, info)
            for key, n in series.items():
                result.rows.append(
                    MetricRow(
                        area=area,
                        period=p.label,
                        series=key,
                        value=n if observed is not None else None,
                        base=observed if q.metric == "severity" else None,
                        partial=partial,
                    )
                )


def market(q: MetricQuery, result: MetricResult, info: dict) -> None:
    receipt, data = rentals.edition("market")
    if receipt["path"].split("/")[0] != info["edition"]:
        raise Unverified
    by_area = {}
    for r in data:
        if (
            r["level"] == "borough"
            and r["metric"] == q.metric
            and r["bedrooms"] is None
            and r["borough"] in q.areas
        ):
            if r["borough"] in by_area:
                raise Unverified
            by_area[r["borough"]] = r["values"]
    result.source = (
        ("StreetEasy" if q.metric == "asking" else "Zillow Research") + " · " + rentals.ATTRIBUTION
    )
    result.notes.extend(
        [
            rentals.DEFINITIONS[q.metric],
            "All homes. Whole months touched by the selection; multiple months use the unweighted "
            "mean of published monthly values, not a pooled median. Local display only; no export.",
        ]
    )
    for area in q.areas:
        monthly = by_area.get(area, {})
        for p in periods(q):
            months = list(p.months())
            values = [v for m in months if (v := monthly.get(m)) is not None]
            result.rows.append(
                MetricRow(
                    area=area,
                    period=p.label,
                    series=q.metric,
                    value=fmean(values) if values else None,
                    n=len(values),
                    partial=p.partial
                    or len(values) < len(months)
                    or p.start.day != 1
                    or (p.end + DAY).day != 1,
                )
            )


def climate(
    q: MetricQuery, result: MetricResult, info: dict, counts: Counts, requests: dict
) -> None:
    weather.edition()
    paths = weather.stores()
    variable = "PRCP" if q.metric == "rain" else "TAVG"
    days = {}
    if len(paths) > 1:
        with snapshot(paths[1]) as db:
            for area, stamp, v, unit in db.execute(
                "SELECT borough,date,value,unit FROM area_daily "
                "WHERE variable=? AND date BETWEEN ? AND ?",
                (variable, q.start.isoformat(), q.end.isoformat()),
            ):
                if unit != weather.UNITS[variable] or (area, stamp) in days:
                    raise Unverified
                days[area, stamp] = v
    result.source += (" + " if result.source else "") + "NOAA nClimGrid-Daily"
    result.notes.append(
        "County gridded estimates, not station readings. Temperature is the daily "
        "mean; precipitation totals cover observed days only. No gap filling."
    )
    if q.metric == "association":
        result.notes.append(
            "Pearson r pairs daily request totals and temperatures on complete "
            "dates only; n = paired days. Seasonality can affect both. Not causal."
        )
    complete = info.get("grid_scaled_through") or info.get("complete_through") or ""
    if info.get("grid_last") and q.end.isoformat() > complete:
        result.notes.append(
            f"County grid coverage ends {info['grid_last']}. Values after {complete} are "
            "preliminary; later station observations do not extend this series."
        )
    for area in q.areas:
        x, y = [], []
        for p in periods(q):
            values = []
            for day in p.days():
                stamp = day.isoformat()
                if (v := days.get((area, stamp))) is None:
                    continue
                values.append(v)
                if q.metric == "association" and stamp <= complete and reconciled(requests, stamp):
                    x.append(v)
                    y.append(counts.get((area, day), 0))
            result.rows.append(
                MetricRow(
                    area=area,
                    period=p.label,
                    series="rain" if variable == "PRCP" else "temperature",
                    n=len(values),
                    value=(sum(values) if variable == "PRCP" else fmean(values))
                    if values
                    else None,
                    partial=p.partial
                    or len(values) != (p.end - p.start).days + 1
                    or p.end.isoformat() > complete,
                )
            )
        if q.metric == "association":
            result.correlations.append(Correlation(area=area, n=len(x), r=corr(x, y)))


def project(q: MetricQuery, counts: Counts, catalogue: list[dict]) -> MetricResult:
    status = {s["id"]: s for s in catalogue}
    result = MetricResult(metric=q.metric, source="", unit=UNITS[q.metric])
    cells = {}
    if q.metric in ACS_KEYS:
        cells = estimates(
            q, result, None if q.survey == "five_year" else status.get("acs1", {}).get("edition")
        )
    if q.metric in WITH_REQUESTS:
        result.source = "NYC Open Data · 311" + (" + " + result.source if result.source else "")
        result.notes.append(
            "Created in New York local time, grouped by reported borough. "
            "Unspecified boroughs are not assigned to any of the five."
        )
        if q.category:
            from backend.app.ai.catalog import CATEGORIES

            variants = [
                c for c in CATEGORIES if c != q.category and c.casefold() == q.category.casefold()
            ]
            if variants:
                result.notes.append(
                    "Exact 311 label only. Excluded case variants: " + ", ".join(variants) + "."
                )
        for area in q.areas:
            base = cells[area][ACS_KEYS[q.metric]] if area in cells else None
            for p in periods(q):
                n, partial = event_value(
                    sum(counts.get((area, d), 0) for d in p.days()), p, status["311"]
                )
                value = n if not cells else (1000 * n / base if base and n is not None else None)
                result.rows.append(
                    MetricRow(
                        area=area,
                        period=p.label,
                        series="requests" if q.metric == "association" else q.metric,
                        value=value,
                        base=base,
                        n=n,
                        partial=partial,
                    )
                )
    if q.metric in ("temperature", "rain", "association"):
        climate(q, result, status["weather"], counts, status.get("311", {}))
    elif q.metric in ("asking", "zori"):
        market(q, result, status["streeteasy" if q.metric == "asking" else "zori"])
    elif q.metric in ("violations", "class_c", "severity"):
        notices(q, result, status["hpd"])
    if any(r.partial for r in result.rows):
        if q.metric in WITH_REQUESTS or q.metric in ("violations", "class_c", "severity"):
            key = "311" if q.metric in WITH_REQUESTS else "hpd"
            info = status[key]
            result.notes.append(
                f"{key.upper()}: observed {info.get('first')} to {info.get('last')}; "
                f"complete through {info.get('complete_through')}."
            )
        result.notes.append(
            "Partial rows have a cut calendar period, provisional dates or missing "
            "coverage. Unavailable values are left blank, not zero."
        )
    return result
