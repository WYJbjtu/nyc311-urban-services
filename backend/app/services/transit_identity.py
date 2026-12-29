"""Crosswalk published MTA identifiers to a *specific* accepted GTFS edition.

A route label match does not reconstruct an earlier service pattern. In particular,
line-level observations never become stop-level measurements. A complex is counted
once, even if multiple platforms, stations or entrances are selected.
"""

import csv
import json
import zipfile
from collections import defaultdict
from contextlib import closing
from dataclasses import dataclass
from functools import lru_cache
from io import TextIOWrapper
from pathlib import Path

import duckdb

from backend.app.db.edition import sha256
from backend.app.services import transit_geo, transit_store

MODES = {"subway": "subway", "staten_island_railway": "sir"}
# MTA publishes a combined JZ and three distinct shuttles. The GTFS express
# variants are not separate performance series. Never backfill W using N.
SUBWAY_LINES = {
    "6X": "6",
    "7X": "7",
    "FX": "F",
    "J": "JZ",
    "Z": "JZ",
    "GS": "S 42nd",
    "FS": "S Fkln",
    "H": "S Rock",
}


@dataclass(frozen=True)
class Identity:
    complexes: dict[str, list[dict]]
    parents: dict[str, str]
    # (mode, source line) -> actual active qualified GTFS IDs
    routes: dict[tuple[str, str], list[str]]
    # (mode, external key/label) -> permitted historical line(s)
    labels: dict[tuple[str, str], set[str]]
    platforms: int
    missing_platforms: list[str]
    entrances: int
    entrance_conflicts: list[str]

    def lines(self, mode: str, selected: str, *, hourly: bool) -> list[str]:
        keys = set()
        for part in selected.upper().split(","):
            names = self.labels.get((mode, part), {part})
            if mode == "bus" and hourly:
                # The fare feed uses the padded GTFS code Q06..Q09 while
                # journey metrics use Q6..Q9. Do not rewrite arbitrary codes.
                names = {f"Q0{n[1]}" if n in ("Q6", "Q7", "Q8", "Q9") else n for n in names}
                if names & {"Q52+", "Q53+"}:
                    names |= {"Q52+", "Q53+"}
            keys.update(names)
        return sorted(keys)

    def identifiers(self, mode: str, key: str) -> list[str]:
        return self.routes.get((mode, key.upper()), [])


def _artifact(root: Path, name: str) -> Path:
    path = root / "raw" / name
    if transit_store.artifact_digest(root, "raw/" + name) != sha256(path):
        raise OSError("Unverified MTA crosswalk")
    return path


@lru_cache(maxsize=2)
def network(root: Path) -> Identity:
    with closing(transit_geo._open(root)) as db:
        places = {
            i: json.loads(p)
            for i, p in db.execute("""
                SELECT id, place FROM stops WHERE id LIKE 'subway:%'
                AND id IN (SELECT id FROM aliases JOIN calls USING(raw) WHERE feed='subway')
            """)
        }
        active = db.execute("""
            SELECT feed, route_id, label, mode FROM routes
            JOIN (SELECT DISTINCT feed, route_id FROM calls) USING(feed, route_id)
            WHERE feed NOT IN ('supplement', 'ferry', 'siferry')
            ORDER BY feed, route_id
        """).fetchall()
    members = defaultdict(list)
    ids: dict[str, str] = {}
    with _artifact(root, "stations.csv").open(encoding="utf-8-sig") as file:
        for row in csv.DictReader(file):
            parent = "subway:" + row["gtfs_stop_id"]
            if parent in places:
                if parent in ids:
                    raise OSError("Conflicting MTA station identifiers")
                ids[parent] = row["complex_id"]
                members[row["complex_id"]].append(places[parent])
    parents = {key: key for key in ids}
    missing_platforms = []
    with zipfile.ZipFile(_artifact(root, "subway.zip")) as archive:
        with TextIOWrapper(archive.open("stops.txt"), encoding="utf-8-sig") as file:
            for item in csv.DictReader(file):
                ref = "subway:" + item["parent_station"]
                if ref in ids:
                    parents["subway:" + item["stop_id"]] = ref
                elif item["parent_station"]:
                    missing_platforms.append(item["stop_id"])
    entrances = 0
    conflicts = []
    with _artifact(root, "entrances.csv").open(encoding="utf-8-sig") as file:
        for row in csv.DictReader(file):
            if all(
                ids.get("subway:" + key.strip()) == row["complex_id"]
                for key in row["gtfs_stop_id"].split(";")
            ):
                entrances += 1
            else:
                conflicts.append(row["gtfs_stop_id"] + ":" + row["complex_id"])
    routes = defaultdict(list)
    labels = defaultdict(set)
    for feed, route, label, mode in active:
        key = route
        if mode == "subway":
            key = SUBWAY_LINES.get(route, route)
        elif mode == "bus" and route in ("Q06", "Q07", "Q08", "Q09"):
            key = label
        elif mode in ("mnr", "lirr", "sir"):
            key = label.removesuffix(" Branch")
        for alias in {key, route, label}:
            # A numeric LIRR code is meaningful only within its own mode.
            labels[mode, alias.upper()].add(key.upper())
        routes[mode, key.upper()].append(f"{feed}:{route}")
        if mode == "bus" and route != key:
            routes[mode, route].append(f"{feed}:{route}")
    return Identity(
        dict(members),
        parents,
        dict(routes),
        dict(labels),
        len(parents) - len(ids),
        missing_platforms,
        entrances,
        conflicts,
    )


def references(db: duckdb.DuckDBPyConnection, static: Identity) -> dict[tuple[str, str], dict]:
    """Prefer the latest reference label; never join multiple name revisions into demand."""
    result = {}
    for key, mode, name, borough, lat, lon in db.execute("""
        SELECT station_complex_id, transit_mode, station_complex, borough, latitude, longitude
        FROM station_reference
        QUALIFY row_number() OVER (PARTITION BY station_complex_id, transit_mode
            ORDER BY last_seen DESC, first_seen DESC, station_complex, borough,
                     latitude, longitude)=1
    """).fetchall():
        region = (borough or "").upper()
        # The MTA point is a complex reference. Retain actual GTFS parent
        # coordinates in map features; do not snap a marker to this reference.
        candidates = [p for p in static.complexes.get(key, []) if p["mode"] == MODES.get(mode)]
        if lat is not None and lon is not None:
            reference = {"lon": lon, "lat": lat}
            candidates.sort(key=lambda p: (transit_geo._distance(reference, p), p["id"]))
            if candidates and transit_geo._distance(reference, candidates[0]) > 1000:
                # Quarantine an implausible ID reuse. Distance never establishes an identity.
                candidates = []
        station_ids = [p["id"] for p in candidates]
        districts = {p.get("district") for p in candidates}
        district = (
            next(iter(districts))
            if len(districts) == 1 and all(p.get("borough") == region for p in candidates)
            else None
        )
        result[mode, key] = {
            "name": name or key,
            "station": station_ids[0] if station_ids else None,
            "stations": station_ids,
            "complex_id": key,
            "borough": region,
            "district": district,
            "lat": lat,
            "lon": lon,
            "matched": bool(station_ids),
        }
    return result
