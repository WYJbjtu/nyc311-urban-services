"""Build a public landmark index offline from official metadata; no user text enters URLs."""

import hashlib
import json
import re
from collections import Counter
from pathlib import Path
from typing import Any

import httpx
import shapefile
from pyproj import Transformer
from shapely.geometry import Point, shape
from shapely.prepared import prep

from backend.app.local_paths import DATA
from backend.app.schemas.geography import BOROUGHS, DISTRICTS

ROOT = Path(__file__).resolve().parents[1]
RAW = DATA / "ai/places"
INDEX = ROOT / "backend/app/ai/public_landmarks.json"
DCP_URL = (
    "https://s-media.nyc.gov/agencies/dcp/assets/files/zip/data-tools/bytes/"
    "community-districts/nycd_25d.zip"
)
REVIEWED = {
    "nycd_25d.zip": "0f93d99d447aa471c9849cdddbc7d4444a0bc72a96b1b83ae571339092fa66c5",
    "oti.json": "192009cf3e051b00bbd2dc7afb494f86a5d356d19398c7375734c7b45100fa80",
    "dot.json": "b8c6b557c6324ba38c55b2777de3687524d51d396e57535daf54434d11aea17e",
    "mta.json": "2bbbe7d099e866ee03416f3ddf5435ab4a96382162be4cccd7e73161d0fe3e51",
}
# Limit the OTI catalog to public places, not addresses or occupants. DOT / MTA are
# complete point layers. No traffic, fare, ridership or request data is needed.
PUBLIC_SITES = """
 (facility_type=3 and facility_domains='4' and feature_name like '%MUSEUM%')
 or (facility_type=4 and facility_domains='8' and feature_name like '% STADIUM'
     and feature_name not like '%CLUBHOUSE%')
 or (facility_type=4 and facility_domains='6' and feature_name like '% ZOO')
 or (facility_type=2 and facility_domains='7' and feature_name like '% UNIVERSITY'
     and feature_name not like '%HALL%' and feature_name not like '%PAVILION%'
     and feature_name not like '%COLLEGE%' and feature_name not like '%SCHOOL%')
 or feature_name in ('CITI FIELD','MADISON SQUARE GARDEN','BARCLAYS CENTER',
 'PENN STATION','GRAND CENTRAL TERMINAL','EMPIRE STATE BUILDING','ROCKEFELLER CENTER',
 'LINCOLN CENTER','QUEENS COLLEGE','NYU MAIN CAMPUS BLDG','NYU TANDON SCHOOL OF ENGINEERING',
 'FORDHAM UNIVERSITY ROSE HILL CAMPUS','FORDHAM UNIVERSITY LINCOLN CENTER CAMPUS',
 'BRYANT PARK','WASHINGTON SQUARE PARK','BROOKLYN BRIDGE PARK','NEW YORK AQUARIUM')
"""
SOURCE = {
    "oti": (
        "data.cityofnewyork.us",
        "t95h-5fsr",
        "placeid,feature_name,the_geom,boroughcode",
        "placeid",
        PUBLIC_SITES,
    ),
    "dot": (
        "data.cityofnewyork.us",
        "5dck-9m6g",
        "plazaname,the_geom,borocode,borocd",
        "plazaname",
        "",
    ),
    "mta": (
        "data.ny.gov",
        "5f5g-n3cz",
        "complex_id,stop_name,latitude,longitude,borough",
        "complex_id",
        "",
    ),
}


def retrieve(path: Path, url: str) -> bytes:
    if not path.exists():
        result = httpx.get(url, timeout=40, follow_redirects=True)
        result.raise_for_status()
        path.write_bytes(result.content)
    raw = path.read_bytes()
    digest = hashlib.sha256(raw).hexdigest()
    print(path.name, len(raw), digest)
    if digest != REVIEWED[path.name]:
        raise ValueError(f"Review changed source before replacing public aliases: {path.name}")
    return raw


def records(key: str) -> list[dict[str, Any]]:
    domain, dataset, fields, order, where = SOURCE[key]
    params = {"$select": fields, "$order": order, "$limit": "5000"}
    if where:
        params["$where"] = " ".join(where.split())
    url = f"https://{domain}/resource/{dataset}.json?{httpx.QueryParams(params)}"
    rows = json.loads(retrieve(RAW / f"{key}.json", url))
    if not isinstance(rows, list) or not 0 < len(rows) < int(params["$limit"]):
        raise ValueError(f"Review empty or truncated {key} metadata")
    return rows


def reviewed() -> list[tuple[str, str, float, float, int]]:
    """Reuse verified reference points; reject cross-borough / offshore ambiguity."""
    text = (ROOT / "frontend/src/analysis/landmarks.ts").read_text()
    matches = re.findall(
        r"name: '([^']+)',\s+short: '[^']+',\s+at: \[(-[\d.]+), ([\d.]+)\],"
        r"[^}]+?views: \['([^']+)'\]",
        text,
    )
    if len(matches) != 11:
        raise ValueError("Review changed orientation sources in docs/map-data-sources.md")
    return [
        ("atlas", name, float(lon), float(lat), BOROUGHS.index(boro) + 1)
        for name, lon, lat, boro in matches
    ]


def build() -> None:
    RAW.mkdir(exist_ok=True, parents=True)
    archive = RAW / "nycd_25d.zip"
    retrieve(archive, DCP_URL)
    with shapefile.Reader(str(archive)) as db:
        polygons = {
            int(row.record.BoroCD): shape(row.shape.__geo_interface__)
            for row in db.iterShapeRecords()
        }
    if (
        len(polygons) != 71
        or not DISTRICTS.keys() <= polygons.keys()
        or not all(poly.is_valid and not poly.is_empty for poly in polygons.values())
    ):
        raise ValueError("Invalid DCP district geometry")
    projected = Transformer.from_crs(4326, 2263, always_xy=True)
    prepared = {cd: prep(poly) for cd, poly in polygons.items()}
    inputs = reviewed()
    for row in records("oti"):
        inputs.append(
            (
                f"oti:{row['placeid']}",
                row["feature_name"].title(),
                *row["the_geom"]["coordinates"],
                int(row["boroughcode"]),
            )
        )
    plaza_codes = {}
    for row in records("dot"):
        if not row["borocode"].isdigit():
            print("Cross-borough plaza; omit", row["plazaname"])
            continue
        plaza_codes[row["plazaname"]] = row["borocd"]
        inputs.append(
            ("dot", row["plazaname"], *row["the_geom"]["coordinates"], int(row["borocode"]))
        )
    for row in records("mta"):
        inputs.append(
            (
                f"mta:{row['complex_id']}",
                row["stop_name"],
                float(row["longitude"]),
                float(row["latitude"]),
                ("M", "Bx", "Bk", "Q", "SI").index(row["borough"]) + 1,
            )
        )
    rows = []
    for source, name, lon, lat, borough in inputs:
        point = Point(*projected.transform(lon, lat))
        codes = [cd for cd, poly in prepared.items() if poly.covers(point)]
        if len(codes) != 1 or codes[0] // 100 != borough:
            print("Unresolved; omit", source, name, codes, borough)
            continue
        code = codes[0]
        if source == "dot" and plaza_codes[name] != str(code):
            print("Borough only", name, code, plaza_codes[name])
            source = "dot:multiple"
        rows.append([source, name, lat, lon, code])
    print("Accepted", Counter(r[0].split(":")[0] for r in rows))
    payload = "[\n" + ",\n".join("  " + json.dumps(row) for row in rows) + "\n]\n"
    INDEX.write_text(payload)
    print("Public reference index", len(payload), hashlib.sha256(payload.encode()).hexdigest())


if __name__ == "__main__":
    build()
