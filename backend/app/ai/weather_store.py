"""Normalize NCEI Daily Summaries metric CSVs; never open or change the academic DB."""

import calendar
import csv
import hashlib
import json
import math
import os
import re
import sqlite3
from collections import Counter, defaultdict
from contextlib import closing
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from backend.app.local_paths import DATA

VARIABLES = ("TMAX", "TMIN", "TAVG", "PRCP", "SNOW", "SNWD")
UNITS = {v: "degC" if v.startswith("T") else "mm" for v in VARIABLES}
LOCAL = DATA / "ai"
VERSIONS = LOCAL / "weather-versions"
POINTER = VERSIONS / "current.json"


def edition_path(key: str | None) -> Path:
    if key is None:
        return LOCAL
    if not re.fullmatch(r"202[56]-\d{2}-\d{2}-[a-f0-9]{16}", key):
        raise ValueError("Invalid weather edition")
    date.fromisoformat(key[:10])
    path = VERSIONS / key
    if path.is_symlink():
        raise ValueError("Weather edition must be local")
    return path


def selected_key() -> str | None:
    if os.getenv("CITYQUERY_RESEARCH") == "1":
        return json.loads(POINTER.read_text())["current"] if POINTER.is_file() else None
    return os.getenv("CITYQUERY_WEATHER_STAGE") or None


# A running server pins both stores and their date contract to the same edition.
EDITION_KEY = selected_key()
BASE = edition_path(EDITION_KEY)
START = date(2025, 1, 1)
END = date.fromisoformat(EDITION_KEY[:10]) if EDITION_KEY else date(2025, 10, 31)
DAYS = (END - START).days + 1
# Reviewed co-location, not a general rule that nearby instruments are interchangeable.
COLOCATED = {"USC00288884": "USW00094741"}


@dataclass(frozen=True)
class Cell:
    station: str
    date: str
    variable: str
    value: float
    kind: str
    attributes: str


def validate_value(variable: str, raw: str, flags: str) -> str:
    """Return quality reason or observed/trace. Do not silently treat a missing report as zero."""
    parts = flags.split(",")
    if not flags and not raw:
        return "missing"
    if not re.fullmatch(r"[A-Za-z0-9]?,[A-Za-z0-9]?,[A-Za-z0-9]?(?:,\d{4})?", flags):
        raise ValueError("Invalid Daily Summaries attributes")
    measurement, quality, source = parts[:3]
    if quality:
        return "quality_flagged"
    if not raw or raw in {"-9999", "-9999.0"}:
        return "missing"
    if not source:
        return "absent_source"
    if measurement in {"I", "P", "L"} or (measurement == "H" and variable == "PRCP"):
        return "uncertain_measurement"
    value = float(raw)
    if not math.isfinite(value) or not (
        -50 <= value <= 55
        if variable.startswith("T")
        else 0 <= value <= (1000 if variable == "PRCP" else 5000)
    ):
        return "implausible"
    if measurement == "T":
        return "trace" if not variable.startswith("T") and value == 0 else "invalid_trace"
    return "observed"


def parse(path: Path, station: str, source_url: str) -> tuple[list[Cell], list[dict]]:
    # Unlike fixed-width .dly values, Daily Summaries metric CSV is already scaled.
    query = parse_qs(urlsplit(source_url).query)
    if query.get("units") != ["metric"] or query.get("stations") != [station]:
        raise ValueError("Invalid station or mixed units")
    valid = []
    rejected = []
    seen = set()
    with path.open(newline="") as stream:
        rows = csv.DictReader(stream, strict=True)
        if rows.fieldnames is None and path.stat().st_size == 0:
            return [], []
        expected = {"DATE", "STATION", *VARIABLES, *(v + "_ATTRIBUTES" for v in VARIABLES)}
        if Counter(rows.fieldnames) != Counter(expected):
            raise ValueError(f"Unexpected Daily Summaries schema for {station}")
        for row in rows:
            if None in row or None in row.values() or row["STATION"] != station:
                raise ValueError("Ragged or foreign station observation")
            day = row["DATE"]
            when = date.fromisoformat(day)
            if when.isoformat() != day or not START <= when <= END:
                raise ValueError("Out-of-scope observation date")
            if day in seen:
                raise ValueError(f"Duplicate observation: {station} {day}")
            seen.add(day)
            active = {}

            def exclude(v: str, reason: str, row: dict = row, day: str = day) -> None:
                rejected.append(
                    dict(
                        station=station,
                        date=day,
                        variable=v,
                        raw=row[v],
                        attributes=row[v + "_ATTRIBUTES"],
                        reason=reason,
                    )
                )

            for var in VARIABLES:
                raw, flags = row[var], row[var + "_ATTRIBUTES"]
                kind = validate_value(var, raw, flags)
                if kind in ("observed", "trace"):
                    active[var] = Cell(station, day, var, float(raw), kind, flags)
                elif raw or flags:
                    exclude(var, kind)
            if "TMIN" in active and "TMAX" in active:
                low, high = active["TMIN"].value, active["TMAX"].value
                if low > high:
                    for var in ("TMIN", "TMAX"):
                        exclude(var, "reversed_extrema")
                        del active[var]
                else:
                    if "TAVG" in active and not low <= active["TAVG"].value <= high:
                        exclude("TAVG", "outside_extrema")
                        del active["TAVG"]
                    if "TAVG" not in active:
                        active["TAVG"] = Cell(
                            station, day, "TAVG", round((low + high) / 2, 2), "derived", ""
                        )
            valid.extend(active.values())
    return valid, rejected


def coverage(cells: list[Cell], inventory: set[str]) -> dict:
    stats = {}
    for var in VARIABLES:
        series = [cell for cell in cells if cell.variable == var]
        counts = Counter(cell.kind for cell in series)
        stats[var] = dict(
            usable=len(series),
            missing=DAYS - len(series),
            observed=counts["observed"],
            trace=counts["trace"],
            derived=counts["derived"],
            source_in_2025_inventory=var in inventory,
            first=min((cell.date for cell in series), default=None),
            last=max((cell.date for cell in series), default=None),
        )
    return dict(days=len({cell.date for cell in cells}), variables=stats)


def canonical_sites(stations: dict, accepted: dict[str, list[Cell]]) -> dict[str, list[str]]:
    groups = defaultdict(list)
    coords = {}
    for sid in sorted(accepted):
        candidate = COLOCATED.get(sid)
        canonical = candidate if candidate in accepted else sid
        s = stations[sid]
        key = s["lat"], s["lon"]
        if (
            candidate
            and canonical != sid
            and any(s[k] != stations[canonical][k] for k in ("name", "lat", "lon"))
        ):
            raise ValueError("Reviewed co-location has changed")
        if coords.setdefault(key, canonical) != canonical:
            raise ValueError("Unreviewed duplicate station coordinates")
        s["site"] = canonical
        groups[canonical].append(sid)
    return groups


def select_site(site: str, records: dict[str, list[Cell]]) -> tuple[dict, list[Cell], list[Cell]]:
    """One series per site and variable, not a day-by-day splice of observation clocks."""
    used = []
    other = []
    overlap = Counter()
    providers = {}
    for var in VARIABLES:
        candidates = {
            sid: [r for r in cells if r.variable == var] for sid, cells in records.items()
        }
        best = max(candidates, key=lambda sid: (len(candidates[sid]), sid == site))
        if not candidates[best]:
            continue
        providers[var] = best
        main = candidates.pop(best)
        values = {r.date: (r.value, r.kind) for r in main}
        used.extend(main)
        for series in candidates.values():
            other.extend(series)
            for r in series:
                if r.date in values:
                    overlap["same" if values[r.date] == (r.value, r.kind) else "conflict"] += 1
                else:
                    overlap["alternate_only"] += 1
    return dict(providers=providers, overlap=dict(overlap)), used, other


SCHEMA = """
CREATE TABLE stations(id TEXT PRIMARY KEY, name TEXT NOT NULL, lat REAL NOT NULL,
    lon REAL NOT NULL, borough TEXT, distance_km REAL NOT NULL, elevation_m REAL, network TEXT);
CREATE TABLE observations(station TEXT REFERENCES stations(id), date TEXT NOT NULL,
    variable TEXT NOT NULL, value REAL NOT NULL,
    kind TEXT NOT NULL CHECK(kind IN ('derived','observed','trace')),
    attributes TEXT NOT NULL, source_station TEXT NOT NULL, unit TEXT NOT NULL,
    PRIMARY KEY(station,date,variable)) WITHOUT ROWID;
CREATE TABLE alternate_series AS SELECT * FROM observations WHERE 0;
CREATE TABLE rejected(station TEXT, date TEXT, variable TEXT,
    raw TEXT, attributes TEXT, reason TEXT);
"""


def persist(
    root: Path, stations: dict, accepted: dict[str, list[Cell]], rejected: list[dict]
) -> dict:
    sites = {}
    with closing(sqlite3.connect(root / "candidate.sqlite")) as db:
        db.executescript("PRAGMA foreign_keys=ON;" + SCHEMA)
        db.executemany(
            "INSERT INTO rejected VALUES(:station,:date,:variable,:raw,:attributes,:reason)",
            rejected,
        )
        for site, ids in canonical_sites(stations, accepted).items():
            s = stations[site]
            db.execute(
                "INSERT INTO stations VALUES(:id,:name,:lat,:lon,:borough,:distance_km,"
                ":elevation_m,:network)",
                s,
            )
            method, used, other = select_site(site, {i: accepted[i] for i in ids})
            inventory = {v for i in ids for v in stations[i]["variables_2025"]}
            sites[site] = dict(source_ids=ids, **method, **coverage(used, inventory))
            for table, series in [("observations", used), ("alternate_series", other)]:
                db.executemany(
                    f"INSERT INTO {table} VALUES(?,?,?,?,?,?,?,?)",
                    [
                        (
                            site,
                            r.date,
                            r.variable,
                            r.value,
                            r.kind,
                            r.attributes,
                            r.station,
                            UNITS[r.variable],
                        )
                        for r in series
                    ],
                )
        db.execute("CREATE INDEX by_variable ON observations(variable,date,station)")
        db.commit()
        if db.execute("PRAGMA integrity_check").fetchone() != ("ok",):
            raise ValueError("SQLite integrity failure")
    return sites


def catalog_window() -> dict:
    if not EDITION_KEY or os.getenv("CITYQUERY_RESEARCH") != "1":
        return {"window": [START.isoformat(), END.isoformat()]}
    status = research_status()
    return dict(
        window=[status["first"], status["last"]],
        scaled_through=status["grid_scaled_through"],
        last_by_product={
            source: {k: v["last"] for k, v in metrics.items()}
            for source, metrics in status["sources"].items()
        },
    )


def research_status() -> dict:
    """Read metadata for the same pair of files selected at process start."""
    if EDITION_KEY:
        data = json.loads((BASE / "status.json").read_bytes())
        data["last_refresh"] = data["validated"]
        data["complete"], data["partial"] = [], []
        for year in range(START.year, END.year + 1):
            for month in range(1, 13):
                first = date(year, month, 1).isoformat()
                if data["first"] <= first <= data["last"]:
                    last = date(year, month, calendar.monthrange(year, month)[1]).isoformat()
                    data["complete" if last <= data["complete_through"] else "partial"].append(
                        first
                    )
        return data
    # A rollback to Phase 2D has no combined status manifest.
    base = json.loads((BASE / "weather/accepted.json").read_bytes())
    extra = json.loads((BASE / "weather-extra/accepted.json").read_bytes())
    first, last = base["period"]
    counts = sum(v["usable"] for s in base["sites"].values() for v in s["variables"].values())
    counts += sum(s["TAVG_days"] for s in extra["stations"].values())
    digest = hashlib.sha256(
        f"{base['sqlite_sha256']}:{extra['sqlite_sha256']}".encode()
    ).hexdigest()
    return dict(
        id="weather",
        edition=digest,
        first=first,
        last=last,
        complete_through=last,
        published=None,
        acquired=max(s["retrieved"] for s in extra["sources"].values()),
        count=counts + extra["grid_values"],
        metrics=list(VARIABLES),
        geographies=["Five NYC boroughs", "30 km station buffer"],
        missing=[],
        notes=["Phase 2D: station coverage varies; county estimates cover TAVG and PRCP."],
        stations=len(base["sites"]) + len(extra["stations"]),
        grid_last=last,
        grid_scaled_through=last,
    )


def build(root: Path, discovery: dict) -> None:
    stations = {sid: dict(s) for sid, s in discovery["stations"].items()}
    accepted = {}
    rejected = []
    not_ready = [s["id"] for s in stations.values() if s["eligible"] and s["status"] != "retrieved"]
    if not_ready:
        raise ValueError(f"Incomplete acquisition: inspect discovery.json; retry {not_ready}")
    for sid, s in stations.items():
        if s["status"] != "retrieved":
            continue
        cells, errors = parse(root / "raw" / s["source"]["file"], sid, s["source"]["url"])
        s["status"] = "accepted" if cells else ("no_usable_values" if errors else "no_observations")
        s["coverage"] = coverage(cells, set(s["variables_2025"]))
        s["excluded"] = dict(Counter(error["reason"] for error in errors))
        rejected.extend(errors)
        if cells:
            accepted[sid] = cells
    if not accepted:
        raise ValueError("No usable observations; keeping previous edition")
    candidate = root / "candidate.sqlite"
    candidate.unlink(missing_ok=True)
    sites = persist(root, stations, accepted, rejected)
    with candidate.open("rb") as stream:
        sha256 = hashlib.file_digest(stream, "sha256").hexdigest()
    report = dict(
        **(discovery | {"stations": stations}),
        sites=sites,
        source_units=UNITS,
        units=UNITS,
        day_basis="NCEI daily observation labels, not necessarily midnight-to-midnight local",
        derived_TAVG="(usable TMAX + usable TMIN) / 2 from same station and date",
        grain="analysis site, date, variable",
        period=[START.isoformat(), END.isoformat()],
        sqlite_sha256=sha256,
        sqlite_bytes=candidate.stat().st_size,
    )
    temp = root / "candidate.json"
    temp.write_text(json.dumps(report, sort_keys=True, indent=2) + "\n")
    candidate.replace(root / "accepted.sqlite")
    temp.replace(root / "accepted.json")
    print(f"{len(accepted)} accepted source IDs, {len(sites)} analysis sites; {sha256}")
