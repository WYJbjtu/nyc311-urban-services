"""Optional, one-shot NYC basemap preparation. Research startup never calls this."""

import argparse
import gzip
import hashlib
import json
import shutil
import sqlite3
from collections import Counter
from collections.abc import Iterator
from contextlib import closing
from math import floor

import httpx
from pyproj import Transformer
from shapely import Geometry, box, get_parts, make_valid, transform, union_all
from shapely.geometry import shape

from backend.app.db.edition import sha256
from backend.app.local_paths import DATA
from scripts import public_streets as streets

ROOT = DATA / "atlas/base"
PARKS = "enfh-gkve"
BUILDINGS = "5zhs-2jue"
HOST = "https://data.cityofnewyork.us"
PARK_FILTER = (
    "retired=false and typecategory in ('Community Park','Nature Area','Recreational Field/Courts',"
    "'Garden','Historic House Park','Flagship Park','Jointly Operated Playground',"
    "'Neighborhood Park','Playground')"
)
PAGE = 50000


def fetch(client: httpx.Client, url: str, **params: str) -> bytes:
    # Count even failed responses and reserve a page on interruption. The residual
    # margin below 1 GB covers discovery probes, headers and transport overhead.
    ledger = ROOT / "bytes.txt"
    used = int(ledger.read_text()) if ledger.exists() else 0
    remaining = min(64_000_000, 900_000_000 - used)
    if remaining <= 0:
        raise ValueError("NYC geometry transfer budget exhausted")
    ledger.write_text(str(used + remaining))
    with client.stream("GET", HOST + url, params=params) as response:
        try:
            response.raise_for_status()
            body = bytearray()
            for chunk in response.iter_bytes(65536):
                body.extend(chunk)
                if response.num_bytes_downloaded > remaining or len(body) > 128_000_000:
                    raise ValueError("Oversized geometry page")
            return bytes(body)
        finally:
            ledger.write_text(str(used + response.num_bytes_downloaded))


def controls(client: httpx.Client, source: str) -> dict:
    geom = "multipolygon" if source == PARKS else "the_geom"
    meta = json.loads(fetch(client, f"/api/views/{source}"))
    if meta["id"] != source:
        raise ValueError("Unexpected NYC source")
    query = {"$select": f"count(*) as n,count({geom}) as shaped,max(objectid) as last"}
    if source == PARKS:
        query["$where"] = PARK_FILTER
    [counts] = json.loads(fetch(client, f"/resource/{source}.json", **query))
    if counts["n"] != counts["shaped"] or not 0 < int(counts["n"]) <= (
        5000 if source == PARKS else 1200000
    ):
        raise ValueError("Unexpected NYC geometry scope")
    return dict(
        source=source,
        agency=meta["attribution"],
        stamp=meta["rowsUpdatedAt"],
        count=int(counts["n"]),
        last=int(counts["last"]),
        geometry=geom,
    )


def acquire(client: httpx.Client, source: str) -> None:
    state = ROOT / f"{source}.json"
    if state.exists() and json.loads(state.read_text()).get("verified"):
        return
    pre = controls(client, source)
    manifest = json.loads(state.read_text()) if state.exists() else {"version": pre, "pages": []}
    if pre != manifest["version"]:
        raise ValueError("NYC geometry changed during retrieval")
    cursor = total = 0
    geom = pre["geometry"]
    print(pre, flush=True)
    while total < pre["count"]:
        path = ROOT / f"{source}-{cursor}.json.gz"
        if total // PAGE >= len(manifest["pages"]):
            where = f"objectid > {cursor}"
            if source == PARKS:
                where += " and " + PARK_FILTER
            params = {
                "$select": f"objectid,{geom}",
                "$order": "objectid",
                "$where": where,
                "$limit": str(PAGE),
            }
            body = fetch(client, f"/resource/{source}.json", **params)
        else:
            body = gzip.decompress(path.read_bytes())
        rows = json.loads(body)
        if len(rows) != min(PAGE, pre["count"] - total):
            raise ValueError("Missing geometry rows")
        for row in rows:
            if int(row["objectid"]) <= cursor or row[geom]["type"] != "MultiPolygon":
                raise ValueError("Unexpected geometry or unstable object IDs")
            cursor = int(row["objectid"])
        item = {"file": path.name, "sha256": hashlib.sha256(body).hexdigest()}
        if total // PAGE >= len(manifest["pages"]):
            tmp = path.with_suffix(".tmp")
            tmp.write_bytes(gzip.compress(body, compresslevel=3, mtime=0))
            tmp.replace(path)
        page = total // PAGE
        if page >= len(manifest["pages"]):
            manifest["pages"].append(item)
        elif manifest["pages"][page] != item:
            raise ValueError("Cached geometry page changed")
        state.write_text(json.dumps(manifest, indent=2))
        total += len(rows)
        print(
            f"{source}: {total} rows, {(ROOT / 'bytes.txt').read_text()} bytes transferred",
            flush=True,
        )
    if controls(client, source) != pre or cursor != pre["last"]:
        raise ValueError("NYC geometry changed during retrieval")
    manifest["verified"] = True
    state.write_text(json.dumps(manifest, indent=2))


def polygons(source: str) -> Iterator[list]:
    manifest = json.loads((ROOT / f"{source}.json").read_bytes())
    version = manifest["version"]
    if version["source"] != source or not manifest["verified"]:
        raise ValueError("Unverified geometry acquisition")
    count = 0
    for item in manifest["pages"]:
        path = ROOT / item["file"]
        if path.resolve().parent != ROOT or path.is_symlink():
            raise ValueError("Unknown geometry page")
        body = gzip.decompress(path.read_bytes())
        if hashlib.sha256(body).hexdigest() != item["sha256"]:
            raise ValueError("Geometry page has changed")
        for row in json.loads(body):
            yield from row[version["geometry"]]["coordinates"]
            count += 1
    if count != version["count"]:
        raise ValueError("Incomplete geometry acquisition")


def shoreline() -> Geometry:
    # The reviewed city districts include parks and special areas. Dissolve shared edges
    # before simplifying so there are no internal boundaries on the land background.
    areas = streets.districts(streets.RAW / "nycd_25d.zip")
    project = Transformer.from_crs(2263, 4326, always_xy=True)
    return transform(union_all(list(areas.values())), project.transform, interleaved=False)


def parts(geo: Geometry) -> Iterator[Geometry]:
    if geo.is_empty:
        return
    if geo.geom_type == "Polygon":
        yield geo
    elif geo.geom_type in ("MultiPolygon", "GeometryCollection"):
        for piece in get_parts(geo):
            yield from parts(piece)


def patches(geo: Geometry, step: float, tolerance: float) -> Iterator[list]:
    # Intersect rather than tile by centroid; a shoreline along the viewport edge
    # should not cost the browser a shape covering most of Manhattan.
    for poly in parts(make_valid(geo.simplify(tolerance))):
        west, south, east, north = poly.bounds
        for x in range(floor(west / step), floor(east / step) + 1):
            for y in range(floor(south / step), floor(north / step) + 1):
                cell = box(x * step, y * step, (x + 1) * step, (y + 1) * step)
                for piece in parts(poly.intersection(cell)):
                    if piece.area >= tolerance**2:
                        yield list(piece.__geo_interface__["coordinates"])


def rounded(points: list) -> list[tuple[float, float]]:
    return [(round(x, 6), round(y, 6)) for x, y in points]


def roads() -> Iterator[dict]:
    if not streets.CSCL.is_file():
        raise ValueError("The reviewed local OTI CSCL image is required")
    rows = streets.segments()  # verifies digest and uniqueness
    # Cartographic emphasis only, not a functional class or routing graph. Use the
    # corridor suffix and continuity within a borough, never the address of a request.
    frequency = Counter((r["boroughcode"], r["full_street_name"]) for r in rows)
    for r in rows:
        street = " ".join(r["full_street_name"].split())
        name = "" if street in streets.GENERIC else street.title()
        count = frequency[r["boroughcode"], r["full_street_name"]]
        major = street.endswith(
            (" EXPY", " PKWY", " FWY", " HWY", " TPKE", " BRG", " BRIDGE", " BLVD")
        ) or street in ("BROADWAY", "GRAND CONC", "FRANKLIN D ROOSEVELT DR")
        rank = 3 if not name else 1 if major else 2 if count >= 30 else 3
        for path in r["the_geom"]["coordinates"]:
            yield {"name": name, "rank": rank, "path": rounded(path)}


def add(db: sqlite3.Connection, kind: str, features: Iterator, low: int, high: int) -> int:
    buildings = kind == "buildings"
    target = "footprints" if buildings else "context"
    count = 0
    for feature in features:
        if kind == "roads":
            points = feature["path"]
            low = {1: 11, 2: 13, 3: 14}[feature["rank"]]
        else:
            feature = [rounded(ring) for ring in feature]
            points = feature[0]
            if len(set(points)) < 3 or points[0] != points[-1]:
                raise ValueError("Degenerate polygon")
        xs, ys = zip(*points, strict=True)
        bounds = (min(xs), max(xs), min(ys), max(ys))
        if not (-74.4 < bounds[0] <= bounds[1] < -73.6 and 40.4 < bounds[2] <= bounds[3] < 41):
            raise ValueError("Unexpected coordinates outside NYC")
        payload = json.dumps(feature, separators=(",", ":"), allow_nan=False).encode()
        row = db.execute("INSERT INTO features VALUES (?,?,?,?)", (kind, low, high, payload))
        db.execute(f"INSERT INTO {target} VALUES (?,?,?,?,?)", (row.lastrowid, *bounds))
        count += 1
    print(kind, count, flush=True)
    return count


def initialize(db: sqlite3.Connection) -> None:
    # Separate indexes: a borough-scale pan must not scan a million buildings.
    db.executescript("""
        CREATE TABLE features(kind TEXT, low INTEGER, high INTEGER, payload BLOB);
        CREATE VIRTUAL TABLE context USING rtree(id,west,east,south,north);
        CREATE VIRTUAL TABLE footprints USING rtree(id,west,east,south,north);
    """)


def build() -> None:
    dbfile = ROOT / "base.tmp"
    dbfile.unlink(missing_ok=True)
    counts = Counter()
    land = shoreline()
    properties = (
        make_valid(shape({"type": "Polygon", "coordinates": rings})) for rings in polygons(PARKS)
    )
    parks = union_all([piece for site in properties for piece in parts(site)]).intersection(land)
    with closing(sqlite3.connect(dbfile)) as db:
        db.executescript("PRAGMA journal_mode=OFF; PRAGMA cache_size=-131072;")
        initialize(db)
        for low, high, step, tol in (
            (11, 12, 0.05, 0.00012),
            (13, 15, 0.02, 0.000025),
            (16, 19, 0.008, 0.000003),
        ):
            for kind, geo in [("land", land), ("parks", parks)]:
                counts[kind] += add(db, kind, patches(geo, step, tol), low, high)
        counts["roads"] = add(db, "roads", roads(), 11, 19)
        counts["buildings"] = add(db, "buildings", polygons(BUILDINGS), 16, 19)
        db.commit()
        if db.execute("PRAGMA quick_check").fetchone() != ("ok",):
            raise ValueError("Failed geometry integrity check")
    manifest = dict(
        counts=counts,
        bytes=dbfile.stat().st_size,
        sha256=sha256(dbfile),
        cscl=streets.DIGEST,
        shoreline=streets.REVIEWED["nycd_25d.zip"],
        sources=[
            json.loads((ROOT / f"{s}.json").read_bytes())["version"] for s in (PARKS, BUILDINGS)
        ],
    )
    dbfile.chmod(0o400)
    dbfile.replace(ROOT / "base.sqlite")
    (ROOT / "index.json").write_text(json.dumps(manifest, indent=2))
    print(json.dumps(manifest))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--acquire", action="store_true")
    args = parser.parse_args()
    ROOT.mkdir(mode=0o700, parents=True, exist_ok=True)
    if shutil.disk_usage(ROOT).free < 3_000_000_000:
        raise ValueError("Insufficient local storage for NYC basemap")
    if args.acquire:
        with httpx.Client(headers={"Accept-Encoding": "gzip"}, timeout=120) as client:
            for source in (PARKS, BUILDINGS):
                acquire(client, source)
    build()
