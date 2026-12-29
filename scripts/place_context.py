"""Offline side contexts for public points in special areas. Never a 311 spatial join."""

import hashlib
import json

import shapefile
from pyproj import Transformer
from shapely.geometry import Point, shape

from backend.app.schemas.geography import DISTRICTS
from scripts.places import INDEX, RAW, REVIEWED


def build() -> None:
    path = RAW / "nycd_25d.zip"
    digest = hashlib.sha256(path.read_bytes()).hexdigest()
    if digest != REVIEWED[path.name]:
        raise ValueError("Expected pinned 25D polygons")
    with shapefile.Reader(str(path)) as db:
        polygons = {
            int(r.record.BoroCD): shape(r.shape.__geo_interface__) for r in db.iterShapeRecords()
        }
    project = Transformer.from_crs(4326, 2263, always_xy=True)
    nearby = {}
    for source, name, lat, lon, code in json.loads(INDEX.read_bytes()):
        if code in DISTRICTS or source == "dot:multiple":
            continue
        p = Point(*project.transform(lon, lat))
        if [cd for cd, poly in polygons.items() if poly.covers(p)] != [code]:
            raise ValueError("Changed landmark assignment")
        distances = sorted(
            (polygons[cd].distance(p) * 1200 / 3937, cd)
            for cd in DISTRICTS
            if cd // 100 == code // 100
        )
        sides = [cd for meters, cd in distances if meters <= 1000]
        if sides:
            nearby[f"{source}:{name}"] = sides
    payload = {
        "district_sha256": digest,
        "index_sha256": hashlib.sha256(INDEX.read_bytes()).hexdigest(),
        "sides": nearby,
    }
    INDEX.with_name("public_sides.json").write_text(json.dumps(payload, indent=2) + "\n")


if __name__ == "__main__":
    build()
