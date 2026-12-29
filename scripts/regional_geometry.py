"""Build a supplemental, local TIGER/Line + OSM index; never modify the NYC index."""

import argparse
import json
import os
import shutil
import sqlite3
import time
from collections import Counter, defaultdict
from collections.abc import Iterator
from contextlib import closing
from datetime import UTC, datetime
from pathlib import Path
from zipfile import ZipFile

import httpx
import osmium
import shapefile
from pyproj import Transformer
from shapely import Geometry, contains_xy, make_valid, prepare, transform, union_all
from shapely.geometry import shape

from backend.app.db.edition import sha256
from scripts.atlas_geometry import ROOT, initialize, patches, rounded

REGIONAL = ROOT / "regional"
RAW = REGIONAL / "raw"
OSM = ROOT.parents[1] / "ai/pedestrian"
TIGER = "https://www2.census.gov/geo/tiger/TIGER2025"
CITY = {"36005", "36047", "36061", "36081", "36085"}
REGION = {
    "36": CITY | {"36059", "36103", "36119", "36079", "36027"},
    "09": {"09120", "09140", "09170", "09190"},
    "34": {"34003", "34017", "34039", "34023"},
}
# TIGER/Line 2025 uses NAD83 geographic coordinates. Keep longitude first in all layers.
PROJECT = Transformer.from_crs(4269, 4326, always_xy=True)


def sources() -> Iterator[tuple[str, str]]:
    for state, counties in REGION.items():
        yield "cousub", state
        for county in sorted(counties):
            yield "areawater", county
            if county not in CITY:
                yield "roads", county


def archive(layer: str, area: str) -> Path:
    return RAW / f"tl_2025_{area}_{layer}.zip"


def acquire() -> None:
    RAW.mkdir(mode=0o700, parents=True, exist_ok=True)
    with httpx.Client(timeout=90.0) as client:
        for layer, area in sources():
            path = archive(layer, area)
            receipt = path.with_suffix(".json")
            if receipt.exists():
                if sha256(path) != json.loads(receipt.read_bytes())["sha256"]:
                    raise ValueError("Cached regional geography changed")
                continue
            url = f"{TIGER}/{layer.upper()}/{path.name}"
            tmp = path.with_suffix(".part")
            with client.stream("GET", url) as response, tmp.open("wb") as out:
                response.raise_for_status()
                for block in response.iter_bytes(65536):
                    out.write(block)
                    if out.tell() > 64 * 1024**2:
                        raise ValueError("Unexpected county file size")
            with ZipFile(tmp) as z:
                if sum(f.file_size for f in z.infolist()) > 512 * 1024**2 or z.testzip():
                    raise ValueError("Invalid TIGER archive")
                if b"North_American_1983" not in z.read(path.stem + ".prj"):
                    raise ValueError("Unexpected TIGER coordinate system")
            tmp.replace(path)
            meta = dict(
                url=url,
                sha256=sha256(path),
                bytes=path.stat().st_size,
                modified=response.headers.get("last-modified"),
                acquired=datetime.now(UTC).isoformat(),
            )
            receipt.write_text(json.dumps(meta, indent=2))
            print(path.name, meta["bytes"], flush=True)


def features(layer: str, area: str) -> Iterator[shapefile.ShapeRecord]:
    path = archive(layer, area)
    if sha256(path) != json.loads(path.with_suffix(".json").read_bytes())["sha256"]:
        raise ValueError("Regional shapefile digest mismatch")
    with shapefile.Reader(str(path), encoding="utf-8") as reader:
        yield from reader.iterShapeRecords()


def territories() -> dict[str, Geometry]:
    result = {}
    for state, counties in REGION.items():
        groups = defaultdict(list)
        for item in features("cousub", state):
            county = item.record.GEOID[:5]
            if county in counties:
                groups[county].append(make_valid(shape(item.shape.__geo_interface__)))
        if groups.keys() != counties:
            raise ValueError("Missing regional jurisdiction")
        for county, parts in groups.items():
            result[county] = transform(union_all(parts), PROJECT.transform, interleaved=False)
    return result


def index(db: sqlite3.Connection, kind: str, items: Iterator, low: int, high: int) -> int:
    target = "footprints" if kind == "buildings" else "overview" if high < 11 else "context"
    count = 0
    for feature in items:
        if kind == "roads":
            points = feature["path"]
            low = {1: 11, 2: 13, 3: 14}[feature["rank"]]
        else:
            feature = [rounded(ring) for ring in feature]
            points = feature[0]
            if len(set(points)) < 3 or points[0] != points[-1]:
                raise ValueError("Degenerate regional polygon")
        xs, ys = zip(*points, strict=True)
        bounds = min(xs), max(xs), min(ys), max(ys)
        if not (-75 < bounds[0] <= bounds[1] < -71 and 40 < bounds[2] <= bounds[3] < 43):
            raise ValueError("Unexpected regional coordinates")
        payload = json.dumps(feature, separators=(",", ":"), allow_nan=False).encode()
        row = db.execute("INSERT INTO features VALUES (?,?,?,?)", (kind, low, high, payload))
        db.execute(f"INSERT INTO {target} VALUES (?,?,?,?,?)", (row.lastrowid, *bounds))
        count += 1
    print(kind, low, high, count, flush=True)
    return count


def roads(county: str) -> Iterator[dict]:
    for item in features("roads", county):
        name = item.record.FULLNAME or ""
        code = item.record.MTFCC
        if code not in {"S1100", "S1200", "S1400", "S1630"}:
            continue
        # TIGER road classes plus a modest intermediate subset for visual hierarchy only.
        rank = (
            1
            if code in {"S1100", "S1200"}
            else 2
            if name.endswith((" Blvd", " Pkwy", " Tpke", " Rd", " Hwy", " Expy", "Broadway"))
            else 3
        )
        paths = item.shape.__geo_interface__
        for path in (
            [paths["coordinates"]] if paths["type"] == "LineString" else paths["coordinates"]
        ):
            xs, ys = PROJECT.transform(*zip(*path, strict=True))
            if len(path) > 1:
                yield {"name": name, "rank": rank, "path": rounded(list(zip(xs, ys, strict=True)))}


def buildings(external: Geometry) -> Iterator[list]:
    path = OSM / "NewYork.osm.pbf"
    if sha256(path) != json.loads((OSM / "source.json").read_bytes())["sha256"]:
        raise ValueError("Unexpected regional OSM extract")
    # Only additional, closed building ways. Neither infer missing buildings nor
    # duplicate NYC's higher-coverage OTI footprints. Exclude clipped OSM rings.
    prepare(external)
    ways = osmium.FileProcessor(path, osmium.osm.NODE | osmium.osm.WAY).with_locations()
    ways = ways.with_filter(osmium.filter.EntityFilter(osmium.osm.WAY)).with_filter(
        osmium.filter.KeyFilter("building")
    )
    for way in ways:
        if way.tags.get("building") == "no" or len(way.nodes) < 4 or not way.is_closed():
            continue
        p = way.nodes[0]
        if not p.location.valid() or not contains_xy(external, p.lon, p.lat):
            continue
        ring = [(n.lon, n.lat) for n in way.nodes if n.location.valid()]
        if len(ring) == len(way.nodes) and len(set(rounded(ring))) >= 3:
            yield [ring]


def build() -> None:
    start = time.monotonic()
    tmp = REGIONAL / "candidate.sqlite"
    tmp.unlink(missing_ok=True)
    counts = Counter()
    areas = territories()
    city = union_all([p for c, p in areas.items() if c in CITY])
    outside = union_all([p for c, p in areas.items() if c not in CITY])
    coverage = city.union(outside)
    with closing(sqlite3.connect(tmp)) as db:
        db.executescript("PRAGMA journal_mode=OFF; PRAGMA cache_size=-65536;")
        initialize(db)
        db.execute("CREATE VIRTUAL TABLE overview USING rtree(id,west,east,south,north)")
        db.execute("CREATE TABLE extent(coverage BLOB, city BLOB)")
        db.execute("INSERT INTO extent VALUES (?,?)", (coverage.wkb, city.wkb))
        for county, polygon in areas.items():
            water_parts = [
                make_valid(shape(item.shape.__geo_interface__))
                for item in features("areawater", county)
                if item.record.AWATER > 0
            ]
            if not water_parts:
                raise ValueError("Missing county water polygons")
            water = transform(
                union_all(water_parts), PROJECT.transform, interleaved=False
            ).intersection(polygon)
            land = polygon.difference(water)
            print(county, len(water_parts), flush=True)
            for low, high, step, tolerance in (
                (7, 10, 0.25, 0.0005),
                (11, 12, 0.08, 0.00010),
                (13, 15, 0.04, 0.000025),
                (16, 19, 0.015, 0.000003),
            ):
                # Subtract explicit water from the same-vintage Census extent. No
                # inverse city mask or inference from missing local street features.
                for kind, geom in (("regional_land", land), ("water", water)):
                    counts[kind] += index(db, kind, patches(geom, step, tolerance), low, high)
            if county not in CITY:
                counts["roads"] += index(db, "roads", roads(county), 11, 19)
            db.commit()
        counts["buildings"] += index(db, "buildings", buildings(outside), 16, 19)
        db.commit()
        if db.execute("PRAGMA quick_check").fetchone() != ("ok",) or min(counts.values()) <= 0:
            raise ValueError("Failed regional integrity check")
    digest = sha256(tmp)
    image = f"regional-{digest[:16]}.sqlite"
    tmp.chmod(0o400)
    tmp.replace(REGIONAL / image)
    manifest = dict(
        image=image,
        sha256=digest,
        bytes=(REGIONAL / image).stat().st_size,
        counts=counts,
        jurisdictions=sorted(areas),
        elapsed=round(time.monotonic() - start, 3),
        built=datetime.now(UTC).isoformat(),
        osm=json.loads((OSM / "source.json").read_bytes()),
        sources=[json.loads(archive(a, b).with_suffix(".json").read_bytes()) for a, b in sources()],
    )
    index_file = REGIONAL / "candidate.json"
    index_file.write_text(json.dumps(manifest, indent=2))
    index_file.replace(REGIONAL / "index.json")
    print(image, counts, manifest["elapsed"], flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--acquire", action="store_true")
    args = parser.parse_args()
    os.umask(0o077)
    if (
        REGIONAL.resolve() != REGIONAL
        or RAW.resolve() != RAW
        or shutil.disk_usage(ROOT).free < 2_000_000_000
    ):
        raise ValueError("Unsafe storage or insufficient space for regional geometry")
    if args.acquire:
        acquire()
    build()
