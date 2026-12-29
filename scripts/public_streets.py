"""Build the local public street/at-grade junction catalogue from OTI CSCL and DCP 25D."""

import gzip
import hashlib
import json
from collections import defaultdict
from pathlib import Path
from typing import Any

import httpx
import shapefile
from pyproj import Transformer
from shapely import STRtree, prepare
from shapely.geometry import MultiLineString, Point, shape
from shapely.ops import nearest_points

from backend.app.ai.streets import INDEX
from backend.app.schemas.geography import DISTRICTS
from scripts.places import RAW, REVIEWED

SOURCE = "https://data.cityofnewyork.us/resource/inkn-q76z.json"
PARAMS = {
    "$select": "objectid,boroughcode,full_street_name,from_level_code,to_level_code,the_geom",
    "$where": "status='2' and full_street_name is not null and rw_type in (1,2,3,4,5,7,10)",
    "$order": "objectid",
    "$limit": "150000",
}
CSCL = INDEX.with_name("cscl.json.gz")
DIGEST = "ec3aab58ceea1233be08cc0b58413c20548093c1165856ea6afeee46e67fda8d"
# Unrelated segments share these non-names. Do not return a spurious single road.
GENERIC = {
    "ALLEY",
    "BIKE PATH",
    "BOARDWALK",
    "CONNECTOR",
    "CONNECTOR RD",
    "DRIVEWAY",
    "JUGHANDLE",
    "PEDESTRIAN AND BIKE PATH LINK",
    "PEDESTRIAN OPAS",
    "PEDESTRIAN PATH",
    "PEDESTRIAN UPAS",
    "PRIVATE DR",
    "UNNAMED ST",
}
type Street = tuple[int, str]
type Coord = tuple[float, float]


def segments() -> list[dict[str, Any]]:
    if not CSCL.exists():
        response = httpx.get(SOURCE, params=PARAMS, timeout=180)
        response.raise_for_status()
        CSCL.write_bytes(gzip.compress(response.content, mtime=0))
    raw = gzip.decompress(CSCL.read_bytes())
    digest = hashlib.sha256(raw).hexdigest()
    if digest != DIGEST:
        raise ValueError(f"Review changed OTI CSCL source before rebuilding: {digest}")
    rows = json.loads(raw)
    if len(rows) >= int(PARAMS["$limit"]) or len({r["objectid"] for r in rows}) != len(rows):
        raise ValueError("Truncated or duplicate street segments")
    return rows


def districts(path: Path) -> dict[int, Any]:
    if hashlib.sha256(path.read_bytes()).hexdigest() != REVIEWED[path.name]:
        raise ValueError("Expected reviewed 25D districts")
    with shapefile.Reader(str(path)) as db:
        polygons = {
            int(r.record.BoroCD): shape(r.shape.__geo_interface__) for r in db.iterShapeRecords()
        }
    if len(polygons) != 71 or not DISTRICTS.keys() <= polygons.keys():
        raise ValueError("Missing 25D districts")
    return polygons


def build() -> None:
    INDEX.parent.mkdir(parents=True, exist_ok=True)
    polygons = districts(RAW / "nycd_25d.zip")
    prepare(list(polygons.values()))
    tree = STRtree(list(polygons.values()))
    codes = list(polygons)
    project = Transformer.from_crs(4326, 2263, always_xy=True)
    unproject = Transformer.from_crs(2263, 4326, always_xy=True)
    lines: dict[Street, list[list[Coord]]] = defaultdict(list)
    nodes: dict[tuple[int, Coord], set[Street]] = defaultdict(set)
    for row in segments():
        boro = int(row["boroughcode"])
        name = " ".join(row["full_street_name"].split())
        if name in GENERIC or "&" in name:
            continue
        street = boro, name
        parts = row["the_geom"]["coordinates"]
        if any(a[-1] != b[0] for a, b in zip(parts, parts[1:], strict=False)):
            raise ValueError("Review disconnected CSCL segment before using its endpoints")
        coords = [parts[0][0], *(point for part in parts for point in part[1:])]
        lines[street].append(list(project.itransform(coords)))
        # Only true endpoint nodes, never 2D crossings at overpasses or intermediate vertices.
        for point, level in ((coords[0], "from_level_code"), (coords[-1], "to_level_code")):
            if row[level] == "13":  # OTI: at grade
                nodes[boro, tuple(point)].add(street)

    streets = []
    ids = {}
    for street, parts in sorted(lines.items()):
        boro, name = street
        line = MultiLineString(parts)
        matches = sorted(
            codes[i] for i in tree.query(line, predicate="intersects") if codes[i] // 100 == boro
        )
        if not matches:
            continue
        # Snap the centroid to an actual roadbed. Never use this point for CD assignment.
        anchor, _ = nearest_points(line, line.centroid)
        ids[street] = len(streets)
        streets.append((name, boro, matches, unproject.transform(anchor.x, anchor.y)))

    junctions = []
    boundary_nodes = 0
    for (boro, coord), names in nodes.items():
        refs = sorted(ids[s] for s in names if s in ids)
        if len(refs) < 2:
            continue
        point = Point(*project.transform(*coord))
        # Retain exact polygon coverage as the admission test. At district edges the
        # two reference layers can disagree by centimetres: expose both sides.
        if not any(codes[i] // 100 == boro for i in tree.query(point, predicate="covered_by")):
            continue
        matches = sorted(
            codes[i]
            for i in tree.query(point, predicate="dwithin", distance=3937 / 1200)
            if codes[i] // 100 == boro
        )
        boundary_nodes += len(matches) > 1
        junctions.append((refs, matches, coord))
    data = json.dumps([streets, junctions], separators=(",", ":")).encode()
    temp = INDEX.with_suffix(".tmp")
    temp.write_bytes(data)
    temp.replace(INDEX)
    print(f"{len(streets)} street names × borough; {len(junctions)} shared at-grade nodes")
    print(f"{boundary_nodes} at-grade nodes within 1 m of multiple district polygons")
    print(f"{INDEX.relative_to(Path.cwd())} {len(data)} bytes {hashlib.sha256(data).hexdigest()}")


if __name__ == "__main__":
    build()
