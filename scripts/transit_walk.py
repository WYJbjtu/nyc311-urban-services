"""Build a reusable, local OSM street index and pin public access nodes per GTFS edition."""

import csv
import json
import shutil
from array import array
from collections import Counter, defaultdict
from datetime import UTC, datetime
from math import ceil, hypot
from pathlib import Path
from time import monotonic

import httpx
import numpy as np
import osmium

from backend.app.db.edition import sha256
from backend.app.local_paths import DATA
from backend.app.services.transit_walk import CELL, Access, Point, Streets, project

CACHE = DATA / "ai/pedestrian"
URL = "https://download.bbbike.org/osm/bbbike/NewYork/NewYork.osm.pbf"
ATTRIBUTION = "© OpenStreetMap contributors · https://www.openstreetmap.org/copyright · ODbL 1.0"
WALK = {"footway", "pedestrian", "path", "steps", "living_street"}
ROAD = {"tertiary", "secondary", "primary", "residential", "unclassified", "service"}
PUBLIC = {"designated", "official", "yes", "permissive", "public"}


def acquire() -> tuple[Path, dict]:
    if CACHE.resolve() != CACHE:
        raise ValueError("Linked pedestrian cache")
    CACHE.mkdir(mode=0o700, exist_ok=True)
    pbf, receipt = CACHE / "NewYork.osm.pbf", CACHE / "source.json"
    if not receipt.is_file():
        part = pbf.with_suffix(".part")
        with httpx.stream("GET", URL, timeout=90) as response, part.open("wb") as out:
            response.raise_for_status()
            for chunk in response.iter_bytes(262144):
                out.write(chunk)
                if out.tell() > 400_000_000:
                    raise ValueError("Unexpected regional extract size")
            if out.tell() != int(response.headers["content-length"]):
                raise ValueError("Incomplete pedestrian extract")
        part.replace(pbf)
        data = {
            "url": URL,
            "license": ATTRIBUTION,
            "last_modified": response.headers["last-modified"],
            "etag": response.headers["etag"],
            "acquired": datetime.now(UTC).isoformat(),
            "bytes": pbf.stat().st_size,
            "sha256": sha256(pbf),
        }
        tmp = receipt.with_suffix(".tmp")
        tmp.write_text(json.dumps(data, indent=2))
        tmp.replace(receipt)
    source = json.loads(receipt.read_bytes())
    if pbf.is_symlink() or source["url"] != URL or sha256(pbf) != source["sha256"]:
        raise ValueError("Unexpected pedestrian source")
    return pbf, source


def private(tags: dict[str, str]) -> bool:
    return tags.get("foot", tags.get("access", "yes")) not in PUBLIC or bool(
        tags.keys() & {"access:conditional", "foot:conditional"}
    )


def above_or_below(tags: dict[str, str]) -> bool:
    return (
        any(tags.get(key, "no") != "no" for key in ("bridge", "tunnel"))
        or tags.get("layer", "0") != "0"
    )


def walkable(tags: dict[str, str]) -> bool:
    # No vehicle-only or conditional access. Conservative symmetric profile:
    # omit directed pedestrian edges rather than routing backwards on escalators.
    if (
        private(tags)
        or tags.get("oneway:foot", "no") != "no"
        or tags.get("foot:backward", "yes") not in PUBLIC
        or tags.get("foot:forward", "yes") not in PUBLIC
        or tags.get("conveying", "no") != "no"
        or tags.get("area") == "yes"
        or tags.get("indoor") == "yes"
        or tags.get("motorroad") == "yes"
        or tags.get("crossing") == "no"
    ):
        return False
    road = tags.get("highway")
    if road in WALK:
        return True
    if road == "cycleway":
        return tags.get("foot") in PUBLIC
    if road not in ROAD or tags.get("service") in {"driveway", "parking_aisle", "emergency_access"}:
        return False
    if tags.get("sidewalk") in {"no", "none", "separate"}:
        return False
    if above_or_below(tags) or road == "primary":
        return (
            tags.get("sidewalk") in {"left", "right", "both", "yes"} or tags.get("foot") in PUBLIC
        )
    return True


def barrier(tags: dict[str, str]) -> bool:
    if above_or_below(tags):
        return False
    return (
        tags.get("railway") in {"rail", "subway", "light_rail"}
        or tags.get("highway") in {"motorway", "trunk", "motorway_link", "trunk_link"}
        or tags.get("barrier") in {"fence", "wall", "retaining_wall", "guard_rail", "city_wall"}
        or tags.get("natural") in {"coastline", "water"}
        or tags.get("waterway") in {"river", "canal", "stream", "riverbank"}
    )


def restrictions(path: Path) -> tuple[set[int], dict[int, tuple[str, Point]]]:
    nodes = osmium.FileProcessor(path, osmium.osm.NODE).with_filter(
        osmium.filter.KeyFilter("barrier", "foot", "access", "crossing", "railway", "ferry")
    )
    networks = {
        "Metro-North Railroad": "mnr",
        "LIRR": "lirr",
        "Staten Island Ferry": "siferry",
        "NYC Ferry": "ferry",
    }
    blocked, doors = set(), {}
    for node in nodes:
        tags = dict(node.tags)
        if (
            private(tags)
            or tags.get("crossing") == "no"
            or tags.get("barrier") in {"wall", "fence", "turnstile", "block", "stile"}
            or (tags.get("barrier") in {"gate", "lift_gate"} and tags.get("foot") not in PUBLIC)
        ):
            blocked.add(node.id)
            continue
        feed = networks.get(tags.get("network") or tags.get("operator"))
        if not feed or tags.get("open") == "no" or tags.get("entrance") == "exit":
            continue
        if tags.get("railway") in {"train_station_entrance", "subway_entrance"} or (
            tags.get("ferry") == "yes" and tags.get("public_transport") == "stop_position"
        ):
            doors[node.id] = feed, (node.location.lon, node.location.lat)
    return blocked, doors


def components(offset: memoryview, neighbor: memoryview) -> tuple[np.ndarray, dict]:
    # Do not snap to tiny disconnected building fragments or isolated drawn steps.
    seen = bytearray(len(offset) - 1)
    counts = Counter()
    for source in range(len(seen)):
        if seen[source]:
            continue
        seen[source] = 1
        stack, size, small = [source], 0, []
        while stack:
            node = stack.pop()
            size += 1
            if size < 100:
                small.append(node)
            for edge in range(offset[node], offset[node + 1]):
                target = neighbor[edge]
                if not seen[target]:
                    seen[target] = 1
                    stack.append(target)
        counts[size] += 1
        if size < 100:
            for node in small:
                seen[node] = 2
    return np.frombuffer(seen, np.uint8) == 1, {
        "walk_components": sum(counts.values()),
        "walk_largest": max(counts),
        "walk_small_nodes": seen.count(2),
    }


def extract(path: Path, folder: Path) -> dict:
    blocked, doors = restrictions(path)
    ways = osmium.FileProcessor(path, osmium.osm.NODE | osmium.osm.WAY).with_locations()
    ways = ways.with_filter(osmium.filter.EntityFilter(osmium.osm.WAY)).with_filter(
        osmium.filter.KeyFilter("highway", "barrier", "railway", "natural", "waterway")
    )
    points, edges, obstacles = array("i"), array("i"), array("i")
    surface = bytearray()
    index: dict[int, int] = {}
    counts = Counter()

    def add(x: int, y: int, snap: bool) -> int:
        points.extend((x, y))
        surface.append(snap)
        return len(surface) - 1

    for way in ways:
        tags = dict(way.tags)
        usable, obstacle = walkable(tags), barrier(tags)
        if not usable and not obstacle:
            continue
        counts["foot_ways" if usable else "barrier_ways"] += 1
        counts["pedestrian_bridges"] += int(usable and tags.get("bridge", "no") != "no")
        counts["pedestrian_tunnels"] += int(usable and tags.get("tunnel", "no") != "no")
        can_snap = not above_or_below(tags)
        previous = None
        for node in way.nodes:
            if not node.location.valid() or (usable and node.ref in blocked):
                previous = None
                continue
            x, y = project((node.lon, node.lat))
            if obstacle:
                if previous is not None:
                    obstacles.extend((*previous, x, y))
                previous = (x, y)
                continue
            # Separate ways can join only through the same OSM node ID. Intermediate
            # points subdivide long segments for snapping, never for intersections.
            if node.ref not in index:
                index[node.ref] = add(x, y, can_snap)
            current = index[node.ref]
            surface[current] |= can_snap
            if previous is not None and previous != current:
                x0, y0 = points[2 * previous], points[2 * previous + 1]
                parts = ceil(hypot(x - x0, y - y0) / 1600)
                for step in range(1, parts):
                    middle = add(
                        x0 + round((x - x0) * step / parts),
                        y0 + round((y - y0) * step / parts),
                        can_snap,
                    )
                    edges.extend((previous, middle))
                    previous = middle
                edges.extend((previous, current))
            previous = current
    counts["blocked_nodes"] = len(blocked)
    counts["osm_nodes"] = len(index)
    portals = [(ref, feed, point, index.get(ref)) for ref, (feed, point) in doors.items()]
    del index, blocked, ways
    xy = np.frombuffer(points, np.int32).reshape(-1, 2)
    pairs = np.frombuffer(edges, np.int32).reshape(-1, 2)
    src, dst = np.concatenate([pairs, pairs[:, ::-1]]).T
    order = src.argsort(kind="stable")
    src, dst = src[order], dst[order]
    degree = np.bincount(src, minlength=len(xy))
    offset = np.cumsum(np.r_[0, degree], dtype=np.int32)
    dx, dy = (xy[dst] - xy[src]).T
    length = np.rint(np.hypot(dx, dy)).clip(min=1).astype(np.int32)
    if len(xy) < 200_000 or length.max() > 1700:
        raise ValueError("Incomplete or invalid pedestrian graph")
    connected, stats = components(memoryview(offset), memoryview(dst))
    counts.update(stats)
    # A terminal on an elevated pier or concourse is usable only on its own
    # connected tagged path; it never becomes a snap target from street level.
    portals = [
        (ref, feed, point, node if node is not None and connected[node] else None)
        for ref, feed, point, node in portals
    ]
    (folder / "portals.json").write_text(json.dumps(portals))
    grid = np.flatnonzero((np.frombuffer(surface, np.uint8) == 1) & connected).astype(np.int32)
    gx, gy = (xy[grid] // CELL).T
    cells = gx * 10_000 + gy
    order = cells.argsort(kind="stable")
    walls = np.frombuffer(obstacles, np.int32).reshape(-1, 2, 2)
    for key, data in {
        "points": xy,
        "offset": offset,
        "neighbor": dst,
        "length": length,
        "grid": grid[order],
        "cells": cells[order],
        "barriers": walls,
    }.items():
        np.save(folder / key, np.ascontiguousarray(data), allow_pickle=False)
    return {
        **counts,
        "walk_nodes": len(xy),
        "walk_edges": len(dst) // 2,
        "walk_km": round(length.sum() / 200_000),
        "barrier_segments": len(walls),
    }


def prepare() -> tuple[Path, dict]:
    pbf, source = acquire()
    version = source["sha256"][:16] + "-v2"
    folder = CACHE / version
    if folder.resolve() != folder:
        raise ValueError("Linked walking index")
    folder.mkdir(exist_ok=True)
    manifest = folder / "index.json"
    if not manifest.exists():
        start = monotonic()
        stats = extract(pbf, folder)
        stats["walk_build_s"] = round(monotonic() - start, 2)
        files = {p.name: sha256(p) for p in [*folder.glob("*.npy"), folder / "portals.json"]}
        tmp = manifest.with_suffix(".tmp")
        tmp.write_text(json.dumps(dict(files=files, source=source, stats=stats), indent=2))
        tmp.replace(manifest)
    data = json.loads(manifest.read_bytes())
    for name, digest in data["files"].items():
        path = folder / name
        if path.resolve().parent != folder or path.is_symlink() or sha256(path) != digest:
            raise ValueError("Corrupt walking index")
    return folder, data["stats"]


def entrances(root: Path, stops: dict[str, Point]) -> dict[str, list[Point]]:
    doors: dict[str, list[Point]] = defaultdict(list)
    complexes: dict[str, list[Point]] = defaultdict(list)
    with (root / "raw/entrances.csv").open(encoding="utf-8-sig") as data:
        for row in csv.DictReader(data):
            if row["entry_allowed"] == row["exit_allowed"] == "YES":
                point = float(row["entrance_longitude"]), float(row["entrance_latitude"])
                for ref in row["gtfs_stop_id"].split(";"):
                    doors["subway:" + ref.strip()].append(point)
                complexes[row["complex_id"]].append(point)
    # Where a constituent station has no separate exterior entrance, use only
    # the nearest bidirectional door of the very same official MTA complex.
    with (root / "raw/stations.csv").open(encoding="utf-8-sig") as data:
        for row in csv.DictReader(data):
            key = "subway:" + row["gtfs_stop_id"]
            group = complexes.get(row["complex_id"])
            if key not in doors and group and key in stops:
                x, y = project(stops[key])
                distance, portal = min(
                    (hypot(project(p)[0] - x, project(p)[1] - y), p) for p in group
                )
                if distance <= 15_000:
                    doors[key] = [portal]
    # MTA's Penn Station page names the southwest corner of 7 Av/33 St as
    # all-hours LIRR access. Use its surveyed MTA passage, not the track point
    # below Madison Square Garden or Moynihan Train Hall (closed overnight).
    gateway = (-73.9914807, 40.7503288)
    if gateway in doors.get("subway:128", []):
        doors["lirr:237"] = [gateway]
    return doors


def build(root: Path, stops: dict[str, Point]) -> dict:
    folder, stats = prepare()
    out = root / "walk"
    if out.resolve() != out:
        raise ValueError("Linked walking edition")
    shutil.copytree(folder, out, dirs_exist_ok=True)
    streets = Streets(out)
    doors = entrances(root, stops)
    # Match a labelled operator's portal only to a unique nearby station in
    # its own GTFS namespace. No walking edge is added to the GTFS centroid.
    portals: dict[str, Access] = defaultdict(dict)
    by_feed: dict[str, dict[str, Point]] = defaultdict(dict)
    for key, coord in stops.items():
        by_feed[key.split(":")[0]][key] = coord
    refs = {}
    for ref, feed, coord, node in json.loads((out / "portals.json").read_bytes()):
        x, y = project(coord)
        radius = 10_000 if feed.endswith("ferry") else 28_000
        candidates = [
            key
            for key, p in by_feed[feed].items()
            if hypot(project(p)[0] - x, project(p)[1] - y) <= radius
        ]
        if len(candidates) != 1:
            continue
        link = (node, 0) if node is not None else streets.snap(coord, 20)
        if link:
            node, gap = link
            portals[candidates[0]][node] = gap, tuple(coord)
            refs[ref] = candidates[0]
    (out / "matches.json").write_text(json.dumps(refs))
    access = {}
    connected = Counter()
    for key, point in stops.items():
        starts = portals.get(key, {})
        # A failed station entrance does not grant fallback access at the platform.
        fallback = [] if key.startswith("subway:") or starts else [point]
        for coord in doors.get(key, fallback):
            link = streets.snap(coord, 35)
            if link:
                node, gap = link
                if node not in starts or gap < starts[node][0]:
                    starts[node] = gap, coord
        if starts:
            connected[key.split(":")[0]] += 1
            access[key] = [[node, gap, coord] for node, (gap, coord) in starts.items()]
    if len(access) < 0.75 * len(stops):
        raise ValueError("Insufficient regional pedestrian connectivity")
    (out / "access.json").write_text(json.dumps(access, separators=(",", ":")))
    (out / "coverage.json").write_text(json.dumps(connected, indent=2))
    return {
        **stats,
        "walk_stops": len(access),
        "walk_unsnapped": len(stops) - len(access),
        "walk_doors": sum(
            len(entries) for key, entries in access.items() if key.startswith("subway:")
        ),
        "walk_osm_portals": len(refs),
    }


if __name__ == "__main__":
    print(prepare()[1])
