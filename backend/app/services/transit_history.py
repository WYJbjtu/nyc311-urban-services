"""Local MTA observations. No raw SQL, arbitrary file paths or network access from a query."""

from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import date, datetime
from functools import lru_cache
from pathlib import Path
from threading import BoundedSemaphore, Lock, Timer
from time import perf_counter
from zoneinfo import ZoneInfo

import duckdb

from backend.app.db.edition import sha256, stamp
from backend.app.schemas.transit_history import HistoryQuery
from backend.app.services import basemap, transit_store
from backend.app.services import transit_identity as identity

DAILY = "sayj-mze2"
MONTHLY = "xfre-bxip"
SUBWAY = "5wq4-mkjj"
BUS = "gxb3-akrn"
SYSTEM = {"subway": "Subway", "bus": "Bus", "lirr": "LIRR", "mnr": "MNR", "sir": "SIR"}
RAIL = {"mnr": "83hw-i6xw", "lirr": "6kq9-5ikh", "sir": "fccm-griq"}
SUBWAY_OPERATIONS = {"otp": "f6rf-2a3t", "incidents": "g937-7k7c", "major": "ereg-mcvp"}
JOURNEYS = {"subway": "r7qk-6tcy", "bus": "8mkn-d32t"}
METRICS = {
    "cjtp": ("percent", "higher", "Customer journeys completed within five minutes of schedule."),
    "otp": ("percent", "higher", "Terminal on-time performance measures trains, not passengers."),
    "wait": ("minutes", "lower", "Mean additional platform or bus-stop time versus schedule."),
    "travel": ("minutes", "lower", "Mean additional onboard time versus schedule."),
    "journey": (
        "minutes",
        "lower",
        "Additional journey time: additional waiting plus onboard minutes for the same population.",
    ),
    "incidents": (
        "incidents",
        "lower",
        "Reported incidents causing one or more train delays, by category.",
    ),
    "major": ("incidents", "lower", "Reported incidents delaying at least 50 trains, by category."),
}
_slots = BoundedSemaphore(3)
_lock = Lock()
_queries = 0
_last_ms: float | None = None


@lru_cache(maxsize=2)
def _verify(path: Path, expected: str, before: tuple[int, int, int]) -> None:
    if sha256(path) != expected or stamp(path) != before:
        raise OSError("Unverified MTA observation image")


def _edition() -> tuple[Path, dict]:
    from scripts import refresh_transit_history

    try:
        # Resolve one atomic pointer for both the rows and their provenance.
        root, manifest = refresh_transit_history.resolve(refresh_transit_history.accepted())
        path = root / "history.duckdb"
        data = manifest["status"]
        if not data.get("available") or data.get("edition") != root.name:
            raise OSError("Historical receipt changed")
        _verify(path, manifest["artifacts"][path.name]["sha256"], stamp(path))
        return path, data
    except (ValueError, TypeError, KeyError, OSError) as exc:
        raise OSError("No verified historical transportation edition") from exc


@contextmanager
def _reader(path: Path) -> Iterator[duckdb.DuckDBPyConnection]:
    if not _slots.acquire(timeout=10):
        raise OSError("Historical analysis is busy")
    try:
        with duckdb.connect(
            str(path),
            read_only=True,
            config={"threads": 2, "memory_limit": "384MB", "enable_external_access": False},
        ) as db:
            timeout = Timer(15, db.interrupt)
            timeout.start()
            try:
                yield db
            finally:
                timeout.cancel()
    except duckdb.Error as exc:
        raise OSError("Historical analysis unavailable") from exc
    finally:
        _slots.release()


@dataclass(frozen=True)
class Selection:
    source: str
    sql: str
    params: list
    order: str
    notes: list[str]


def _citation(q: HistoryQuery) -> str:
    if q.kind == "daily":
        return DAILY
    if q.kind in ("monthly", "yoy"):
        return MONTHLY
    if q.kind == "reliability":
        if q.network in RAIL:
            return RAIL[q.network]
        return SUBWAY_OPERATIONS.get(q.indicator, JOURNEYS[q.network])
    return BUS if q.network == "bus" else SUBWAY


def _window(q: HistoryQuery) -> list:
    return [q.start or date(2025, 1, 1), q.end or date.max]


def _today() -> date:
    return datetime.now(ZoneInfo("America/New_York")).date()


def _system(q: HistoryQuery) -> Selection:
    mode = SYSTEM[q.network]
    if q.kind == "daily":
        return Selection(
            DAILY,
            f'SELECT date, count AS value FROM "{DAILY}" WHERE mode = ? AND date BETWEEN ? AND ?',
            [mode, *_window(q)],
            "date DESC",
            ["Preliminary daily estimates. Do not add a separate SIR count to Subway."],
        )
    agencies = ["NYCT Bus", "MTA Bus"] if q.network == "bus" else [mode]
    notes = [
        "Published monthly ridership, not unique passengers. Months are dated on the first day."
    ]
    if len(agencies) == 2:
        notes.append("Combined NYCT Bus and MTA Bus only where both agencies report.")
    sql = f"""
        WITH series AS (
            SELECT month AS date, sum(ridership) AS value FROM "{MONTHLY}"
            WHERE agency IN (SELECT unnest(?)) GROUP BY month
            HAVING count(*) = ? AND count(DISTINCT agency) = ? AND count(ridership) = ?
        )
    """
    params = [agencies, len(agencies), len(agencies), len(agencies), *_window(q)]
    if q.kind == "yoy":
        # Match before applying the selected *current* interval, then exclude
        # any partial calendar month in New York or in the user's interval.
        sql += """
            SELECT a.date, a.value, b.value AS prior,
                   100 * (a.value - b.value) / nullif(b.value, 0) AS change_pct,
                   sum(a.value) OVER () AS _current, sum(b.value) OVER () AS _prior
            FROM series a JOIN series b ON b.date = a.date - INTERVAL 1 YEAR
            WHERE a.date >= ? AND last_day(a.date) <= ? AND last_day(a.date) < ?
        """
        params.append(_today())
        notes.append("Same complete months one year apart, relative to the earlier year.")
    else:
        sql += "SELECT date, value FROM series WHERE date BETWEEN ? AND ?"
    return Selection(MONTHLY, sql, params, "date DESC", notes)


def _hourly(q: HistoryQuery, static: identity.Identity, places: dict) -> Selection:
    source = _citation(q)
    clauses = ["transit_timestamp >= ?", "transit_timestamp < ? + INTERVAL 1 DAY"]
    params = _window(q)
    notes = ["Transfers included. Estimates are not unique passengers or measured crowding."]
    if source == SUBWAY:
        mode = "subway" if q.network == "subway" else "staten_island_railway"
        clauses.append("transit_mode = ?")
        params.append(mode)
        key = "station_complex_id AS complex_id"
        notes.append("Entry estimates count each complex once, not once per line or entrance.")
        if q.district:
            notes.append(
                "Only unambiguous districts consistent with the source borough are included."
            )
        if q.station or q.district or q.borough:
            selected = {static.parents.get(i) for i in q.station.split(",")} if q.station else set()
            eligible = [
                code
                for (network, code), p in places.items()
                if network == mode
                and (not selected or selected.intersection(p["stations"]))
                and (not q.borough or q.borough == p["borough"])
                and (not q.district or q.district == p["district"])
            ]
            clauses.append("station_complex_id IN (SELECT unnest(?::VARCHAR[]))")
            params.append(eligible)
    else:
        key = "bus_route AS route"
        if q.route:
            clauses.append("bus_route IN (SELECT unnest(?))")
            params.append(static.lines("bus", q.route, hourly=True))
        notes.append(
            "Bus boardings by route; no operator field. Q52 and Q53 SBS are reported together."
        )
    if q.hour is not None:
        clauses.append("hour(transit_timestamp) = ?")
        params.append(q.hour)
    day = "CASE WHEN isodow(transit_timestamp) <= 5 THEN 'weekday' ELSE 'weekend' END"
    if q.day != "all":
        clauses.append(day + " = ?")
        params.append(q.day)
    order = "value DESC NULLS LAST, " + ("complex_id" if source == SUBWAY else "route")
    if q.kind == "profile":
        key = f"{day} AS day, hour(transit_timestamp) AS hour"
        order = "hour, day"
        notes.append("New York hour. Average per observed date at this hour. Missing is not zero.")
    sql = f"""
        SELECT {key},
            CASE WHEN count(ridership)=count(*) THEN sum(ridership) END AS value,
            CASE WHEN count(transfers)=count(*) THEN sum(transfers) END AS transfers,
            count(DISTINCT transit_timestamp::DATE) AS days,
            min(transit_timestamp::DATE) AS observed_from,
            max(transit_timestamp::DATE) AS observed_through
        FROM "{source}" WHERE {" AND ".join(clauses)} GROUP BY ALL
    """
    return Selection(source, sql, params, order, notes)


def _performance(q: HistoryQuery, static: identity.Identity) -> Selection:
    mode, metric, source = q.network, q.indicator, _citation(q)
    notes = [
        METRICS[metric][2],
        "Historical service context, not a live status or a prediction for a particular trip.",
    ]
    parts = ["month BETWEEN ? AND ?"]
    params = _window(q)
    fields = ["month AS date"]
    route = "line"
    order = "date DESC, route"
    if mode in ("lirr", "mnr"):
        route = "branch_line"
        fields.extend(["otp * 100 AS value", "'all' AS period"])
        notes.append("Final arrival within 5 min 59 s. Branch and system series are separate.")
    elif mode == "sir":
        route = "'SIR'"
        fields.extend(
            [
                "on_time_performance * 100 AS value",
                "day_time AS period",
                "scheduled_trips AS population",
            ]
        )
        parts.append("day_time = ?")
        params.append("7-Day" if q.day == "all" else q.day.title())
        notes.append(
            "SIR arrivals within six minutes; excludes delays from ferry connection holds."
        )
    elif metric in SUBWAY_OPERATIONS:
        weekday = q.day != "weekend"
        parts.append("day_type = ?")
        params.append(1 if weekday else 2)
        fields.append("'weekday' AS day" if weekday else "'weekend' AS day")
        if metric == "otp":
            fields.extend(
                ["terminal_on_time_performance * 100 AS value", "num_sched_trips AS population"]
            )
        else:
            category, count = (
                ("category", "count") if metric == "major" else ("reporting_category", "incidents")
            )
            fields.extend([f"{count} AS value", f"{category} AS category"])
            order += ", category NULLS LAST, value"
            notes.append(
                "Unreported lines, categories and months are not evidence of zero incidents."
            )
    else:
        wait, travel = "additional_platform_time", "additional_train_time"
        if mode == "bus":
            route = "route_id"
            wait, travel = "additional_bus_stop_time", "additional_travel_time"
            fields.extend(["number_of_customers AS population", "trip_type AS service", "borough"])
            order += ", service, borough"
        else:
            fields.append("num_passengers AS population")
        measure = {
            "cjtp": "customer_journey_time * 100",
            "wait": wait,
            "travel": travel,
            "journey": f"{wait} + {travel}",
        }[metric]
        parts.append("replace(lower(period), '-', '') = ?")
        params.append(q.period or "peak")
        fields.extend([f"{measure} AS value", "replace(lower(period), '-', '') AS period"])
    if mode == "subway":
        notes.append("Express variants are not separate. JZ is combined; shuttles are distinct.")
    if q.route:
        parts.append(f"upper({route}) IN (SELECT unnest(?))")
        params.append(static.lines(mode, q.route, hourly=False))
    fields.append(f"{route} AS route")
    sql = f'SELECT {", ".join(fields)} FROM "{source}" WHERE {" AND ".join(parts)}'
    return Selection(source, sql, params, order, notes)


def _page(db: duckdb.DuckDBPyConnection, series: Selection, q: HistoryQuery) -> dict:
    sql = f"""SELECT *, count(*) OVER () AS _total FROM ({series.sql})
              ORDER BY {series.order} LIMIT ? OFFSET ?"""
    result = db.execute(sql, [*series.params, q.limit, q.offset])
    names = [d[0] for d in result.description]
    rows = [dict(zip(names, values, strict=True)) for values in result.fetchall()]
    total = rows[0]["_total"] if rows else 0
    if not rows and q.offset:
        total = db.execute(f"SELECT count(*) FROM ({series.sql})", series.params).fetchone()[0]
    page = dict(rows=rows, total=total, limit=q.limit, offset=q.offset)
    if q.kind == "yoy" and rows:
        current, prior = rows[0]["_current"], rows[0]["_prior"]
        page["summary"] = dict(
            value=current,
            prior=prior,
            change_pct=(current - prior) * 100 / prior if prior else None,
            months=total,
        )
    for row in rows:
        for key in list(row):
            if key.startswith("_"):
                del row[key]
            elif isinstance(row[key], date):
                row[key] = row[key].isoformat()
    return page


def _decorate(page: dict, q: HistoryQuery, static: identity.Identity, places: dict) -> None:
    for row in page["rows"]:
        if "days" in row:
            row["average"] = row["value"] / row["days"] if row["value"] is not None else None
        if "complex_id" in row:
            mode = "subway" if q.network == "subway" else "staten_island_railway"
            ref = places.get((mode, row["complex_id"]))
            if ref:
                row.update(ref)
                if q.station:
                    selected = (static.parents.get(i) for i in q.station.split(","))
                    row["station"] = next(
                        (i for i in selected if i in row["stations"]), row["station"]
                    )
            else:
                row.update(station=None, stations=[], matched=False)
        if "route" in row:
            row["route_ids"] = static.identifiers(q.network, row["route"] or "")
            if q.kind == "bus" and row["route"] in ("Q52+", "Q53+"):
                row["route_ids"] = static.identifiers("bus", "Q52+") + static.identifiers(
                    "bus", "Q53+"
                )
            row["matched"] = bool(row["route_ids"])


def analyze(**kwargs: object) -> dict:
    """One validated operation for the read API, local comparisons and Assistant."""
    global _queries, _last_ms
    start = perf_counter()
    q = HistoryQuery.model_validate(kwargs)
    path, data = _edition()
    source = next((s for s in data["sources"] if s["id"] == _citation(q)), None)
    if source is None:
        raise OSError("This MTA series is not available in the accepted edition")
    root = transit_store.active()
    static = identity.network(root)
    with _reader(path) as db:
        places = identity.references(db, static) if source["id"] == SUBWAY else {}
        if q.kind == "reliability":
            selection = _performance(q, static)
        elif q.kind in ("station", "profile", "bus"):
            selection = _hourly(q, static, places)
        else:
            selection = _system(q)
        page = _page(db, selection, q)
        _decorate(page, q, static, places)
    if any(
        note.startswith(("Partial coverage", "Missing dates")) for note in source.get("notes", [])
    ):
        selection.notes.append("Partial acquisition. See Data Status for missing periods.")
    unit, better, _ = METRICS.get(q.indicator, ("rides", None, ""))
    elapsed = round((perf_counter() - start) * 1000, 2)
    with _lock:
        _queries += 1
        _last_ms = elapsed
    return dict(
        **page,
        kind=q.kind,
        mode=q.network,
        edition=data["edition"],
        static_edition=root.name,
        metric=q.indicator,
        unit=unit,
        better=better,
        first=source["first"],
        last=source["last"],
        citation=selection.source,
        notes=selection.notes,
        elapsed_ms=elapsed,
    )


@lru_cache(maxsize=2)
def _coverage(path: Path, root: Path, sources: tuple[str, ...]) -> list[dict]:
    static = identity.network(root)
    rows = []

    def record(kind: str, total: int, missing: list[str]) -> None:
        rows.append(
            dict(kind=kind, total=total, matched=total - len(missing), unmatched=sorted(missing))
        )

    record("platforms", static.platforms + len(static.missing_platforms), static.missing_platforms)
    record(
        "entrances", static.entrances + len(static.entrance_conflicts), static.entrance_conflicts
    )
    with _reader(path) as db:
        if SUBWAY in sources:
            references = identity.references(db, static)
            # Count historical keys, not just those in the latest reference file.
            # The tram is in the fare data but has no accepted GTFS here.
            observed = db.execute(
                f'SELECT DISTINCT transit_mode, station_complex_id FROM "{SUBWAY}"'
            ).fetchall()
            for mode, key in {**identity.MODES, "tram": "tram"}.items():
                subset = [
                    references.get((m, code), dict(complex_id=code, district=None, matched=False))
                    for m, code in observed
                    if m == mode
                ]
                record(
                    "station" if key == "subway" else key,
                    len(subset),
                    [p["complex_id"] for p in subset if not p["matched"]],
                )
                if key == "subway":
                    record(
                        "district",
                        len(subset),
                        [p["complex_id"] for p in subset if not p["district"]],
                    )
        for source, mode, col, label in (
            (BUS, "bus", "bus_route", "bus"),
            (JOURNEYS["bus"], "bus", "route_id", "bus_performance"),
            (JOURNEYS["subway"], "subway", "line", "subway_performance"),
            (RAIL["lirr"], "lirr", "branch_line", "lirr"),
            (RAIL["mnr"], "mnr", "branch_line", "mnr"),
        ):
            if source in sources:
                codes = [
                    i[0]
                    for i in db.execute(
                        f'SELECT DISTINCT {col} FROM "{source}" WHERE {col} IS NOT NULL'
                    ).fetchall()
                ]
                record(label, len(codes), [i for i in codes if not static.identifiers(mode, i)])
    return rows


def status() -> dict:
    """No data downloads. Performance counters refer only to this process."""
    try:
        path, data = _edition()
        static = transit_store.active()
        sources = data["sources"]
        matching = _coverage(path, static, tuple(s["id"] for s in sources))
        summary = dict(
            available=True,
            edition=data["edition"],
            static_edition=static.name,
            geography=basemap.validation(static.name),
            sources=sources,
            matching=matching,
        )
    except (OSError, ValueError, KeyError):
        summary = dict(available=False, edition="", static_edition="", sources=[], matching=[])
    with _lock:
        return dict(**summary, queries=_queries, last_ms=_last_ms)
