"""Local weather adapter and spatial/temporal join to the reviewed 311 aggregate algebra."""

import hashlib
import json
import math
import sqlite3
from collections import defaultdict
from contextlib import closing
from datetime import date
from functools import cache
from pathlib import Path
from statistics import fmean

from pyproj import Geod
from shapely.geometry import shape
from sqlalchemy import Connection

from backend.app.ai import semantic
from backend.app.ai.datasets import (
    VARIABLES,
    WEATHER_COVERAGE,
    Facts,
    Member,
    Point,
    Series,
    Station,
    Study,
    StudyResult,
)
from backend.app.ai.semantic import InvalidAction, Table, Unverified
from backend.app.ai.weather_stats import describe, period, weekly
from backend.app.ai.weather_store import BASE, EDITION_KEY, UNITS, research_status
from backend.app.schemas.geography import BOROUGHS, DISTRICTS

ROOT = Path(__file__).resolve().parents[3]
STORE = BASE / "weather/accepted.sqlite"
GEOD = Geod(ellps="WGS84")
Counts = dict[tuple[str, date], int]
Observations = dict[tuple[str, date], tuple[float, bool]]
Coordinates = tuple[float, float]


def counts(c: Connection, study: Study) -> Counts:
    """The ONLY 311 input is a verified grouped query, before any display/top cut."""
    query = study.requests()
    if study.by_borough and not study.boroughs:
        # Five named panels only. A sixth unjoinable 'unspecified' series would
        # also overflow the grouped-query bound on a two-year daily study.
        query = query.model_copy(update={"boroughs": list(BOROUGHS)})
    table = Table(id="aggregate", query=query)
    rows = semantic.collect(c, query, table)
    if table.coverage != "complete":
        raise InvalidAction("Use verified complete 311 dates for linked studies.")
    result = {}
    for row in rows:
        area = row.labels[0] if len(row.labels) > 1 else ""
        key = (area, date.fromisoformat(row.labels[-1]))
        if key in result or row.count is None or row.count < 0:
            raise Unverified
        result[key] = row.count
    return result


@cache
def centers() -> dict[str, Coordinates]:
    path = ROOT / "frontend/public/geography/nyc-districts.geojson"
    polygons = json.loads(path.read_text())["features"]
    anchors = {}
    for f in polygons:
        p = f["properties"]
        point = shape(f["geometry"]).centroid
        anchors[str(p["district"] or p["borough"])] = point.x, point.y
    # A reproducible geographic reference, not a population-weighted center.
    anchors["NYC"] = tuple(fmean(anchors[b][i] for b in BOROUGHS) for i in (0, 1))
    return anchors


def stores() -> list[Path]:
    extra = STORE.parent.parent / "weather-extra" / "accepted.sqlite"
    if EDITION_KEY or extra.exists() or extra.with_suffix(".json").exists():
        return [STORE, extra]
    return [STORE]


def edition() -> str:
    hashes = []
    for path in stores():
        if not path.is_file() or not path.with_suffix(".json").is_file():
            raise Unverified
        manifest = json.loads(path.with_suffix(".json").read_bytes())
        with path.open("rb") as f:
            digest = hashlib.file_digest(f, "sha256").hexdigest()
        if (
            manifest.get("sqlite_sha256") != digest
            or manifest.get("units") != UNITS
            or (hashes and manifest.get("baseline_sha256") != hashes[0])
        ):
            raise Unverified
        hashes.append(digest)
    combined = (
        hashes[0] if len(hashes) == 1 else hashlib.sha256(":".join(hashes).encode()).hexdigest()
    )
    if (
        EDITION_KEY
        and (BASE / "status.json").is_file()
        and combined != research_status()["edition"]
    ):
        raise Unverified
    return combined


def load(q: Study) -> tuple[list[Station], Observations]:
    """Open the published snapshot read-only, never the staging file. Reject ambiguous grains."""
    observations = {}
    stations = {}
    for path in stores():
        with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=2)) as db:
            db.execute("BEGIN")
            sites = db.execute(
                "SELECT id,name,lat,lon,borough,distance_km,network FROM stations ORDER BY id"
            ).fetchall()
            source_ids = set()
            for sid, name, lat, lon, borough, km, network in sites:
                if sid in stations:
                    raise Unverified
                source_ids.add(sid)
                stations[sid] = Station(
                    id=sid,
                    network="NOAA GHCN-Daily" if path == STORE else network,
                    name=name,
                    lat=lat,
                    lon=lon,
                    borough=borough,
                    distance_km=km,
                    days=dict.fromkeys(VARIABLES, 0),
                )
            # Stream in primary-key order to check duplicates without a second
            # in-memory copy of two years of observations for all six metrics.
            previous = None
            cells = db.execute(
                "SELECT station,date,variable,value,kind,unit FROM observations "
                "WHERE date BETWEEN ? AND ? ORDER BY station,date,variable",
                (q.start, q.end_inclusive),
            )
            for sid, day, variable, value, kind, unit in cells:
                key = (sid, day, variable)
                if (
                    key == previous
                    or sid not in source_ids
                    or variable not in VARIABLES
                    or unit != UNITS[variable]
                    or kind not in {"observed", "derived", "trace"}
                    or value is None
                    or not math.isfinite(value)
                    or (kind == "derived" and variable != "TAVG")
                    or (kind == "trace" and (value != 0 or variable.startswith("T")))
                ):
                    raise Unverified
                previous = key
                s = stations[sid]
                s.days[variable] += 1
                s.derived += int(kind == "derived")
                if q.variable == variable and q.operation != "coverage":
                    observations[sid, date.fromisoformat(day)] = value, kind == "derived"
    if not stations:
        raise Unverified
    if set(q.stations) - stations.keys():
        raise InvalidAction("Unknown station ID. Discover validated IDs via coverage first.")
    return list(stations.values()), observations


def coverage(result: StudyResult, stations: list[Station]) -> None:
    q = result.query
    groups = defaultdict(list)
    areas = q.boroughs or list(BOROUGHS)
    if q.districts:
        areas = [DISTRICTS[q.districts[0]][0]]
        result.notes.append("Inventory by parent borough, not physical district membership.")
    for s in stations:
        if (not q.stations or s.id in q.stations) and (s.borough in areas or s.borough is None):
            groups[s.borough].append(s)
            result.stations.append(s)
    for area in [*areas, None]:
        subset = groups[area]
        metrics = {
            "stations": len(subset),
            "days": len(q.days),
            "derived": sum(s.derived for s in subset),
            "complete_all_six": sum(all(n == len(q.days) for n in s.days.values()) for s in subset),
        }
        for k in VARIABLES:
            n = sum(s.days[k] for s in subset)
            metrics.update(
                {
                    k + "_stations": sum(s.days[k] > 0 for s in subset),
                    k + "_days": n,
                    k + "_complete": sum(s.days[k] == len(q.days) for s in subset),
                }
            )
        result.rows.append(Facts(label=area or "External references", metrics=metrics))
    result.notes.append(
        "Inventory includes partial and precipitation-only stations. Days per variable "
        "include derived TAVG. External stations are not assigned to boroughs."
    )


def select(
    q: Study, stations: list[Station], area: str, anchor: Coordinates, local: bool
) -> tuple[str, list[Member]]:
    """Choose a stable panel over the window, never chase the nearest observation each day."""
    method = "separate" if q.operation in {"sensitivity", "compare"} else q.method
    if method == "auto":
        method = "nearest" if local and not q.stations else "mean"
    candidates = []
    inside = set()
    days = len(q.days)
    for s in stations:
        available = s.days[q.variable]
        if not available or available < days * q.min_coverage:
            continue
        km = GEOD.inv(*anchor, s.lon, s.lat)[2] / 1000
        here = s.borough is not None and (area == "NYC" or s.borough == area)
        if here:
            inside.add(s.id)
        if q.stations:
            if s.id not in q.stations:
                continue
        elif method in {"nearest", "idw"} or local and method == "separate":
            if km > 30:
                continue
        elif area != "NYC" and (
            q.operation == "sensitivity" or q.operation == "compare" and q.include_external
        ):
            # For nearby comparisons don't skip a closer site in the next NYC borough
            # or use a site >30 km from this reference just because it's near the city.
            if km > 30 or (s.borough is None and not q.include_external):
                continue
        elif not here and not (q.include_external and s.borough is None):
            continue
        candidates.append(Member(id=s.id, distance_km=round(km, 3)))
    # For unattended summaries/exposures prefer a stable complete panel. A partial local
    # record remains available via an explicit site, method or comparison. Don't fill gaps.
    if q.method == "auto" and not q.stations and method in {"mean", "nearest"}:
        full = {s.id for s in stations if s.days[q.variable] == days}
        complete = [m for m in candidates if m.id in full]
        if complete:
            # Retain a broader panel (e.g. a partial Staten Island rain gauge) when
            # fully observed members alone guarantee the daily contributor threshold.
            if method == "nearest" or len(complete) < math.ceil(0.8 * len(candidates)):
                candidates = complete
        elif method == "mean" and area != "NYC":
            nearby = [s for s in stations if s.id in full]
            _, proxy = select(
                q.model_copy(update={"method": "nearest"}), nearby, area, anchor, local
            )
            if proxy:
                return "proxy", proxy
    candidates.sort(key=lambda m: (m.distance_km, m.id))
    if method == "idw":
        candidates = [m for m in candidates if m.distance_km <= 30]
        if len(candidates) < 3:
            return method, []
    if method == "nearest":
        return "proxy", [m for m in candidates[:1] if m.distance_km <= 30]
    if (
        not candidates
        and q.method == "auto"
        and not q.stations
        and method == "mean"
        and area != "NYC"
    ):
        return select(q.model_copy(update={"method": "nearest"}), stations, area, anchor, local)
    if len(candidates) == 1:
        return (
            "proxy" if local or q.linked or candidates[0].id not in inside else "station"
        ), candidates
    return method, candidates


def build(
    q: Study,
    label: str,
    method: str,
    members: list[Member],
    obs: Observations,
    counts_by_day: dict[date, int] | None,
) -> Series:
    minimum = max(3 if method == "idw" else 1, math.ceil(0.8 * len(members)))
    points = []
    for day in q.days:
        available = [(m, *obs[m.id, day]) for m in members if (m.id, day) in obs]
        value = None
        if len(available) >= minimum:
            weights = (
                [max(0.1, m.distance_km) ** -2 for m, _, _ in available]
                if method == "idw"
                else None
            )
            value = fmean([v for _, v, _ in available], weights=weights)
        points.append(
            Point(
                date=day.isoformat(),
                value=value,
                count=counts_by_day.get(day, 0) if counts_by_day is not None else None,
                contributors=len(available),
                derived=sum(d for _, _, d in available),
                ids=[m.id for m, _, _ in available],
            )
        )
    return series(q, label, method, members, points)


def series(q: Study, label: str, method: str, members: list[Member], points: list[Point]) -> Series:
    return Series(
        label=label,
        method=method,
        members=members,
        period=period(points, q),
        points=weekly(points, q.variable) if q.grain == "week" else points,
    )


def gridded(q: Study, area: str, daily: dict[date, int] | None) -> Series:
    """NOAA county area averages are estimates, not sites or panel members."""
    if len(stores()) == 1:
        raise InvalidAction("No accepted county grid snapshot")
    with closing(sqlite3.connect(stores()[1].as_uri() + "?mode=ro", uri=True, timeout=2)) as db:
        rows = db.execute(
            "SELECT date,value,unit FROM area_daily WHERE borough=? AND variable=? "
            "AND date BETWEEN ? AND ? ORDER BY date",
            (area, q.variable, q.start, q.end_inclusive),
        ).fetchall()
    actual = {stamp: (value, unit) for stamp, value, unit in rows}
    if len(actual) != len(rows) or (not EDITION_KEY and len(rows) != len(q.days)):
        raise Unverified
    points = []
    for day in q.days:
        stamp = day.isoformat()
        value, unit = actual.get(stamp, (None, None))
        if stamp in actual and (
            unit != UNITS[q.variable]
            or not math.isfinite(value)
            or (q.variable == "PRCP" and value < 0)
        ):
            raise Unverified
        points.append(
            Point(
                date=stamp,
                value=value,
                contributors=0,
                derived=0,
                count=daily.get(day, 0) if daily is not None else None,
            )
        )
    return series(q, area + " · NOAA nClimGrid-Daily", "grid", [], points)


def analyze(
    q: Study, wid: str, totals: Counts | None, landmark: Coordinates | None = None
) -> StudyResult:
    if q.linked != (totals is not None):
        raise Unverified
    result = StudyResult(id=wid, query=q, stations=[])
    if not STORE.exists():
        result.notes.append("No accepted local weather snapshot. No observations available.")
        return result
    result.edition_sha256 = edition()
    if q.end_inclusive > WEATHER_COVERAGE.get("scaled_through", q.end_inclusive):
        result.notes.append("Recent weather is provisional; the latest local day may be partial.")
    if q.method == "grid" and (
        q.variable not in {"TAVG", "PRCP"}
        or q.stations
        or q.districts
        or landmark
        or not (q.by_borough or q.boroughs)
        or q.operation not in {"summary", "association"}
        or q.include_external
    ):
        raise InvalidAction("Grid needs borough(s), TAVG/PRCP, summary or association and no sites")
    if landmark and (q.by_borough or len(q.boroughs) > 1):
        raise InvalidAction("One landmark needs one geographic scope")
    stations, observations = load(q) if q.method != "grid" else ([], {})
    if q.operation == "coverage":
        coverage(result, stations)
        if result.edition_sha256 != edition():
            raise Unverified
        return result
    if q.districts:
        areas = [DISTRICTS[q.districts[0]][0]]
    else:
        areas = q.boroughs or (list(BOROUGHS) if q.by_borough else ["NYC"])
    selected = set()
    for area in areas:
        label = str(q.districts[0]) if q.districts else area
        anchor = landmark or centers()[label]
        local = bool(q.districts or landmark)
        key = area if q.by_borough or len(areas) > 1 else ""
        daily = {d: n for (b, d), n in totals.items() if b == key} if totals is not None else None
        method, members = (
            select(q, stations, area, anchor, local) if q.method != "grid" else ("grid", [])
        )
        if not members:
            if method == "grid" or (
                q.method == "auto"
                and not q.stations
                and not local
                and area != "NYC"
                and q.operation in {"summary", "association"}
                and q.variable in {"TAVG", "PRCP"}
                and len(stores()) > 1
            ):
                result.series.append(gridded(q, area, daily))
                describe(result, [len(result.series) - 1])
                continue
            result.notes.append(label + ": insufficient usable stations; no estimate.")
            continue
        if q.operation in {"compare", "sensitivity"} and len(members) == 1:
            result.notes.append(label + ": only one eligible site; no cross-station comparison.")
        positions = []
        for group in [[m] for m in members] if method == "separate" else [members]:
            positions.append(len(result.series))
            ids = [m.id for m in group]
            selected.update(ids)
            name = label + " · " + (ids[0] if len(group) == 1 else method)
            kind = method if method != "separate" else ("proxy" if local or q.linked else "station")
            result.series.append(build(q, name, kind, group, observations, daily))
        describe(result, positions)
    if set(q.stations) - selected:
        result.notes.append(
            "Requested but not used (coverage, distance or method): "
            + ", ".join(sorted(set(q.stations) - selected))
        )
    if result.edition_sha256 != edition():
        raise Unverified
    result.stations = [s for s in stations if s.id in selected]
    methods = {s.method for s in result.series}
    if "grid" in methods:
        result.notes.append(
            "NOAA nClimGrid-Daily county area estimates from interpolated "
            "GHCN-Daily fields, not stations or local readings; TAVG from extremes. "
            "Prefer period comparisons, not precise individual days."
        )
    if EDITION_KEY:
        if "grid" in methods:
            manifest = json.loads(stores()[1].with_suffix(".json").read_bytes())
            preliminary = sorted(
                {
                    name.split("-")[2]
                    for name in manifest["sources"]
                    if name.endswith("-prelim.csv")
                    and q.start[:7].replace("-", "")
                    <= name.split("-")[2]
                    <= q.end_inclusive[:7].replace("-", "")
                }
            )
            if preliminary:
                result.notes.append(
                    "Preliminary nClimGrid month(s): "
                    + ", ".join(preliminary)
                    + "; others scaled. Missing days excluded."
                )
        if any(s.period["missing_days"] for s in result.series):
            result.notes.append(
                "Weather observations do not cover every requested day. Totals include only "
                "days with values; not full-period totals."
            )
    if result.stations:
        result.distance_origin = (
            "landmark"
            if landmark
            else "district_centroid"
            if q.districts
            else "city_reference"
            if areas == ["NYC"]
            else "borough_centroid"
        )
        result.notes.append(
            f"Minimum {q.variable} coverage {100 * q.min_coverage:g}%. Distance in km "
            f"from {result.distance_origin} (city reference: mean of borough centroids)."
        )
        if (
            q.method == "auto"
            and not q.stations
            and not methods & {"grid", "idw"}
            and q.operation in {"summary", "association"}
        ):
            result.notes.append(
                "Prefer complete local panel, else complete nearby proxy within 30 km. "
                "For a landmark or district use nearest suitable proxy."
            )
        if any(s.network != "NOAA GHCN-Daily" for s in result.stations):
            result.notes.append(
                "Supplemental TAVG is a local calendar-day mean of hourly observations "
                "(>=90% of slots, all 6-hour blocks), not an extremes midpoint."
            )
    if methods & {"mean", "idw"}:
        result.notes.append(
            "Daily estimates require 80% of panel; equal mean or IDW (inverse squared km, "
            "floor 0.1 km, at least 3 within 30 km); not area-weighted."
        )
    if q.operation == "compare" and areas != ["NYC"] and q.include_external and not q.stations:
        result.notes.append(
            "Nearby station comparison includes other boroughs and external sites within "
            "30 km of the reference, not a county estimate. Check common dates before comparing."
        )
    if q.operation == "sensitivity" and areas != ["NYC"] and not q.stations:
        result.notes.append(
            "Area sensitivity uses nearby stations within 30 km. "
            "A proxy may lie outside the complaint area."
        )
    if "proxy" in methods:
        result.notes.append(
            "Station proxy, not local weather measurement. Automatic nearest within 30 km "
            "can be outside area."
        )
    if q.variable == "TAVG" and any(s.derived for s in result.stations):
        result.notes.append("Derived TAVG = midpoint of TMAX/TMIN, not necessarily a 24-hour mean.")
    if q.grain == "week":
        result.notes.append(
            "Complete Mon–Sun weeks only for chart/fits. Partial edge bins are NOT source gaps. "
            "Sum counts, PRCP and SNOW; average other variables. Use daily_n, daily_mean and "
            "daily_sum_mm for the full period, including valid days in partial weeks."
        )
    if q.linked:
        if q.by_borough and not q.boroughs:
            result.notes.append(
                "Five named boroughs only; unassigned requests have no matching weather panel."
            )
        result.notes.append(
            "Weather day t vs NYC creation date t+lag (grain units); station cutoffs "
            "vary. Separate fits, not independent samples. No causal inference."
        )
    result.notes = list(dict.fromkeys(result.notes))
    return result
