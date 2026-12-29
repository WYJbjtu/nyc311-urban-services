"""Compare local map results to native GTFS points and un-generalized TIGER water."""

import csv
import json
import os
import time
from collections import defaultdict
from datetime import UTC, datetime
from io import TextIOWrapper
from pathlib import Path
from zipfile import ZipFile

import shapefile
from shapely import LineString, Point, Polygon, STRtree, make_valid
from shapely.geometry import shape

from backend.app.services import basemap, transit_geo, transit_store
from scripts.regional_geometry import REGIONAL, archive, sources

CASES = {
    "lirr": ["23", "125", "141", "142", "180", "211", "219", "359"],
    "mnr": ["18", "59", "124", "149"],
    "subway": ["101", "H04", "S09"],
    "siferry": ["stgeorge"],
}


def gtfs(path: Path, kind: str) -> list[dict]:
    with (
        ZipFile(path) as data,
        TextIOWrapper(data.open(f"{kind}.txt"), encoding="utf-8-sig") as rows,
    ):
        return list(csv.DictReader(rows))


def raw_shapes(path: Path) -> STRtree:
    trips = defaultdict(list)
    for row in gtfs(path, "shapes"):
        trips[row["shape_id"]].append(
            (int(row["shape_pt_sequence"]), float(row["shape_pt_lon"]), float(row["shape_pt_lat"]))
        )
    return STRtree(
        [
            LineString([(x, y) for _, x, y in sorted(points)])
            for points in trips.values()
            if len(points) > 1
        ]
    )


def raw_water() -> STRtree:
    polygons = []
    for layer, area in sources():
        if layer == "areawater":
            with shapefile.Reader(str(archive(layer, area))) as reader:
                polygons.extend(
                    make_valid(shape(row.shape.__geo_interface__))
                    for row in reader.iterShapeRecords()
                    if row.record.AWATER > 0
                )
    return STRtree(polygons)


def contains(polys: list, pt: Point) -> bool:
    return any(Polygon(rings[0], rings[1:]).covers(pt) for rings in polys)


def verify() -> dict:
    root = transit_store.active()
    report = dict(
        edition=root.name,
        geometry=json.loads((REGIONAL / "index.json").read_bytes())["sha256"],
        checked=datetime.now(UTC).isoformat(),
        samples=[],
        raw_water={},
    )
    water = raw_water()
    with (root / "raw/entrances.csv").open() as file:
        entrances = {
            (float(x["entrance_longitude"]), float(x["entrance_latitude"]))
            for x in csv.DictReader(file)
        }
    for src in [*CASES, "ferry"]:
        path = root / "raw" / f"{src}.zip"
        shapes = raw_shapes(path)
        places = [x for x in gtfs(path, "stops") if not x.get("parent_station")]
        count = 0
        for place in places:
            lon, lat = float(place["stop_lon"]), float(place["stop_lat"])
            pt = Point(lon, lat)
            count += bool(len(water.query(pt, predicate="intersects")))
            uid = place["stop_id"]
            if uid not in CASES.get(src, []):
                continue
            bounds = (lon - 0.008, lat - 0.004, lon + 0.008, lat + 0.004, 16)
            network = transit_geo.viewport(root, *bounds, date="2026-12-23")
            [marker] = [s for s in network["places"] if s["id"] == f"{src}:{uid}"]
            assert (marker["lon"], marker["lat"]) == (lon, lat)
            if src in {"lirr", "mnr"} and uid not in {"59", "180"}:
                assert not marker.get("borough") and not marker.get("district")
            assert all((s["lon"], s["lat"]) in entrances for s in network["entrances"])
            mode = "sir" if uid == "S09" else "ferry" if src == "siferry" else src
            points = [
                Point(p)
                for line in network["lines"]
                if line["mode"] == mode
                for p in line["points"]
            ]
            # At ports other operators share the ferry mode. Compare the selected feed's
            # shape rather than assuming every line in the viewport is the same operator.
            if src == "siferry":
                assert all(
                    len(water.query(Point(x, y), predicate="intersects")) > 0
                    for x, y in [(-74.045, 40.673), (-74.037, 40.68)]
                )
            else:
                assert points and all(
                    shapes.geometries[shapes.nearest(p)].distance(p) < 1e-7 for p in points
                )
            start = time.perf_counter()
            payload = basemap.viewport(*bounds)
            ms = (time.perf_counter() - start) * 1000
            drawing = json.loads(payload)
            assert contains(drawing["regional_land"], pt) and not contains(drawing["water"], pt)
            assert drawing["roads"]
            report["samples"].append(
                dict(
                    name=place["stop_name"],
                    id=marker["id"],
                    lon=lon,
                    lat=lat,
                    roads=len(drawing["roads"]),
                    buildings=len(drawing["buildings"]),
                    entrances=len(network["entrances"]),
                    bytes=len(payload),
                    ms=round(ms, 2),
                    gtfs_vertices=len(points) if src != "siferry" else None,
                )
            )
        report["raw_water"][src] = dict(stops=len(places), intersects=count)
        if src not in {"ferry", "siferry"}:
            assert count == 0
    assert len(report["samples"]) == sum(map(len, CASES.values()))
    for zoom in [9, 11, 13, 16]:
        harbor = json.loads(basemap.viewport(-74.046, 40.672, -74.044, 40.674, zoom))
        assert contains(harbor["water"], Point(-74.045, 40.673))
    return report


if __name__ == "__main__":
    os.umask(0o077)
    out = REGIONAL.parents[2] / "phase3b-geo"
    out.mkdir(exist_ok=True)
    if not __debug__:
        raise RuntimeError("Run without -O; this validation uses assertions")
    result = verify()
    receipt = out / f"check-{time.time_ns()}.json"
    receipt.write_text(json.dumps(result, indent=2))
    # Only expose aggregate checks to the research Lab, not sample coordinates.
    rail = [result["raw_water"][key] for key in ("lirr", "mnr", "subway")]
    summary = {
        "edition": result["edition"],
        "geometry": result["geometry"],
        "checked": result["checked"],
        "rail": sum(item["stops"] for item in rail),
        "intersections": sum(item["intersects"] for item in rail),
        "samples": len(result["samples"]),
        "vertices": sum(item["gtfs_vertices"] or 0 for item in result["samples"]),
    }
    temporary = receipt.with_suffix(".part")
    temporary.write_text(json.dumps(summary))
    temporary.replace(out / "verified.json")
    print(receipt, result["raw_water"], len(result["samples"]))
