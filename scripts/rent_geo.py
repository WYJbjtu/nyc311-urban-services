"""Acquire NYC OTI ZCTAs; build offline, non-equivalence overlays for rental context."""

import argparse
import gzip
import hashlib
import json
import re
from collections import defaultdict
from datetime import UTC, datetime
from pathlib import Path

import httpx
from pyproj import Transformer
from shapely import Geometry, STRtree, transform, union_all
from shapely.geometry import MultiLineString, Point, shape

from backend.app.ai.discovery import DIRECTORY, REVIEWED
from backend.app.ai.geography import PublicArea
from backend.app.ai.rent_geo import FT_M, ROOT, area_key
from backend.app.ai.streets import _display
from backend.app.schemas.geography import BOROUGHS, DISTRICTS
from scripts.acs_geography import ARCHIVES, encode, require, write
from scripts.public_discovery import OUT, SOURCES, verified
from scripts.public_streets import CSCL, DIGEST, GENERIC

PROJECT = Transformer.from_crs(4326, 2263, always_xy=True)
INPUT_SHA = "8e88115e89dfbb9154096fbdbcf13a33397a49aa5e1d90f92a6a24210f93e616"
DICTIONARY_SHA = "ddc6b9320b4daf6006783883f667d2a3f6146f921684a9498e9402b7435e2dde"
ID = "35j5-n34v"
ATTACHMENTS = "sa-core-blob-storage-us-east-1-fedramp-prod.s3-fips.us-east-1.amazonaws.com"
SERVICE = "https://data.cityofnewyork.us"
VIEW = f"{SERVICE}/api/views/{ID}"
DATA = f"{SERVICE}/resource/{ID}.json"
FIELDS = "zcta5,arealand,areawater,intptlon,intptlat,the_geom"


def digest(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


def schema(meta: dict) -> None:
    types = {c["fieldName"]: c["dataTypeName"] for c in meta["columns"]}
    require(
        meta["id"] == ID
        and meta["provenance"] == "official"
        and "read" in meta["rights"]
        and meta["name"] == "ZIP Code Tabulation Areas"
        and all(
            types[f] == ("multipolygon" if f == "the_geom" else "text") for f in FIELDS.split(",")
        ),
        "Unexpected NYC OTI dataset, permission or schema",
    )


def verify(folder: Path) -> dict:
    manifest = json.loads((folder / "source.json").read_bytes())
    require(
        manifest["version"] == 1 and manifest["id"] == ID and manifest["edition"] == folder.name,
        "Wrong source edition",
    )
    for name in ("view.json", "dictionary.xlsx", "roster.json", "areas.json", "after.json"):
        receipt = manifest["files"][name]
        raw = (folder / name).read_bytes()
        require(
            len(raw) == receipt["bytes"] and digest(raw) == receipt["sha256"],
            "ZCTA source integrity failure",
        )
    for name in ("view.json", "after.json"):
        meta = json.loads((folder / name).read_bytes())
        schema(meta)
        require(manifest["rowsUpdatedAt"] == meta["rowsUpdatedAt"], "ZCTAs changed during read")
    return manifest


def acquire(folder: Path) -> None:
    if (folder / "source.json").is_file():
        verify(folder)
        return
    folder.mkdir(parents=True, exist_ok=False)
    files = {}
    with httpx.Client(timeout=60) as client:

        def get(name: str, url: str, **params: str) -> bytes:
            response = client.get(url, params=params)
            original = str(response.url)
            if name == "dictionary.xlsx" and response.status_code == 303:
                target = httpx.URL(response.headers["Location"])
                require(
                    target.scheme == "https" and target.host == ATTACHMENTS,
                    "Unexpected NYC Open Data attachment host",
                )
                try:
                    response = client.get(target)
                except httpx.HTTPError:
                    raise ValueError("Dictionary unavailable") from None
            require(
                response.status_code == 200, f"Unexpected {name} response: {response.status_code}"
            )
            data = response.content
            require(0 < len(data) <= 50 * 1024**2, "Unexpected ZCTA document size")
            files[name] = dict(
                url=original,
                retrieved=datetime.now(UTC).isoformat(),
                sha256=digest(data),
                bytes=len(data),
                wire=response.num_bytes_downloaded,
                modified=response.headers.get("Last-Modified"),
            )
            write(folder / name, data)
            return data

        meta = json.loads(get("view.json", VIEW))
        schema(meta)
        (attachment,) = meta["metadata"]["attachments"]
        require(
            bool(re.fullmatch(r"[0-9a-f-]{36}", attachment["assetId"])), "Unexpected OTI dictionary"
        )
        book = get(
            "dictionary.xlsx",
            VIEW + "/files/" + attachment["assetId"],
            download="true",
            filename=attachment["filename"],
        )
        require(book.startswith(b"PK"), "Invalid dictionary")
        get(
            "roster.json",
            DATA,
            **{"$select": "zcta5,arealand,areawater", "$order": "zcta5", "$limit": "500"},
        )
        get("areas.json", DATA, **{"$select": FIELDS, "$order": "zcta5", "$limit": "500"})
        get("after.json", VIEW)
    write(
        folder / "source.json",
        encode(
            dict(
                version=1,
                edition=folder.name,
                id=ID,
                rowsUpdatedAt=meta["rowsUpdatedAt"],
                files=files,
            )
        ),
    )
    verify(folder)
    print(folder.name, sum(f["bytes"] for f in files.values()), "source bytes")


def polygons(folder: Path, land: dict[str, Geometry]) -> tuple[dict, dict, dict]:
    records = json.loads((folder / "areas.json").read_bytes())
    roster = json.loads((folder / "roster.json").read_bytes())
    require(
        len(records) == 221
        and roster == [{k: row[k] for k in ("zcta5", "arealand", "areawater")} for row in records],
        "Roster differs from geometry table",
    )
    valid, borough, clipped = {}, {}, {}
    for row in records:
        key = row["zcta5"]
        require(
            bool(re.fullmatch(r"[0-9]{5}", key)) and key not in valid and key not in clipped,
            "Invalid or duplicate ZCTA",
        )
        polygon = shape(row["the_geom"])
        require(
            polygon.geom_type == "MultiPolygon" and polygon.is_valid and polygon.area > 0,
            "Invalid ZCTA geometry",
        )
        inside = polygon.covers(Point(float(row["intptlon"]), float(row["intptlat"])))
        local = transform(polygon, PROJECT.transform, interleaved=False)
        areas = {k: g.intersection(local).area for k, g in land.items() if g.intersects(local)}
        # DCP shoreline polygons can include lakes: use Census land + water for
        # the OTI clipping check and DCP only to verify borough overlap.
        share = local.area / FT_M**2 / (int(row["arealand"]) + int(row["areawater"]))
        require(
            inside == (share > 0.5) and 0 < share < 1.05 and sum(areas.values()) > 0,
            "Review ambiguous NYC ZCTA",
        )
        if not inside:
            clipped[key] = round(share, 6)
            continue
        valid[key] = local
        borough[key] = [
            k
            for k in sorted(areas, key=areas.get, reverse=True)
            if areas[k] >= 0.01 * sum(areas.values())
        ]
    require(len(valid) == 211 and len(clipped) == 10, "Review changed ZCTA coverage")
    return valid, borough, clipped


class Overlay:
    def __init__(self, polygons: dict[str, Geometry], borough: dict[str, list[str]]) -> None:
        self.codes = list(polygons)
        self.tree = STRtree(list(polygons.values()))
        self.borough = borough

    def matches(self, footprint: Geometry, borough: str | None = None) -> list[str]:
        """Exclude overlay slivers. Never weight rent by land area."""
        ranks = []
        threshold = footprint.area * 0.01
        for i in self.tree.query(footprint, predicate="intersects"):
            code = self.codes[i]
            if borough and borough not in self.borough[code]:
                continue
            area = self.tree.geometries[i].intersection(footprint).area
            if area > 0 and area >= threshold:
                ranks.append((-area, code))
        return [code for _, code in sorted(ranks)]


def directory(overlay: Overlay, names: Overlay) -> tuple[dict, dict]:
    raw = DIRECTORY.read_bytes()
    parks = (OUT / "enfh-gkve-sites.json").read_bytes()
    require(
        digest(raw) == REVIEWED and digest(parks) == SOURCES["enfh-gkve"][2],
        "Unverified directory or parks",
    )
    ntas = {r["NTA2020"]: g for r, g in verified("nta")}
    parcels = {r["gispropnum"]: r["multipolygon"] for r in json.loads(parks)}
    result, contexts = {}, {}
    for row in json.loads(raw):
        if row["kind"] not in ("area", "neighborhood"):
            continue
        ref = row.pop("reference")
        row.pop("aliases")
        area = PublicArea(**row)
        if area.note.startswith("NYC Parks"):
            geometry = transform(shape(parcels[ref]), PROJECT.transform, interleaved=False)
        else:
            geometry = union_all([ntas[n] for n in ref.split("+")])
        if area.kind == "area":
            geometry = geometry.buffer(250 * FT_M).difference(geometry)
        # Match discovery._distinct's first-source choice for otherwise identical labels.
        result.setdefault(area_key(area), overlay.matches(geometry, area.borough))
        contexts.setdefault(area_key(area), names.matches(geometry, area.borough))
    return result, contexts


def roads(overlay: Overlay, names: Overlay) -> tuple[dict, dict]:
    raw = gzip.decompress(CSCL.read_bytes())
    require(digest(raw) == DIGEST, "Unverified street catalogue")
    parts = defaultdict(list)
    for row in json.loads(raw):
        name = " ".join(row["full_street_name"].split())
        if name in GENERIC or "&" in name:
            continue
        boro = BOROUGHS[int(row["boroughcode"]) - 1]
        parts[boro, name].extend(row["the_geom"]["coordinates"])
    result, contexts = {}, {}
    for (boro, name), lines in parts.items():
        g = transform(MultiLineString(lines), PROJECT.transform, interleaved=False)
        key = boro + ":" + _display(name)
        require(key not in result, "Review same-label roads")
        corridor = g.buffer(35 * FT_M)
        result[key] = overlay.matches(corridor, boro)
        contexts[key] = names.matches(corridor, boro)
    return result, contexts


def build(folder: Path) -> None:
    source = verify(folder)
    require(
        source["files"]["areas.json"]["sha256"] == INPUT_SHA
        and source["files"]["dictionary.xlsx"]["sha256"] == DICTIONARY_SHA,
        "Review changed OTI data or dictionary before use",
    )
    cds = {r["BoroCD"]: g for r, g in verified("district")}
    land = {
        b: union_all([g for code, g in cds.items() if code // 100 == i])
        for i, b in enumerate(BOROUGHS, 1)
    }
    keep, borough, clipped = polygons(folder, land)
    overlay = Overlay(keep, borough)
    ntas = [(r, g) for r, g in verified("nta") if r["NTAType"] == "0"]
    residential = {r["NTAName"]: g for r, g in ntas}
    nta_boros = {r["NTAName"]: [BOROUGHS[r["BoroCode"] - 1]] for r, _ in ntas}
    require(len(residential) == len(ntas) == 197, "Unexpected residential NTA names")
    names = Overlay(residential, nta_boros)
    area, nta_area = directory(overlay, names)
    street, nta_street = roads(overlay, names)
    zcta = dict(
        wkb={key: g.wkb_hex for key, g in keep.items()},
        borough=borough,
        district={str(k): overlay.matches(cds[k]) for k in DISTRICTS},
        cdta={r["CDTA2020"]: overlay.matches(g) for r, g in verified("cdta")},
        tract={r["GEOID"]: overlay.matches(g) for r, g in verified("tract")},
        area=area,
        street=street,
    )
    nta = dict(
        wkb={key: g.wkb_hex for key, g in residential.items()},
        borough=nta_boros,
        district={str(k): names.matches(cds[k], DISTRICTS[k][0]) for k in DISTRICTS},
        area=nta_area,
        street=nta_street,
    )
    data = {"zcta": zcta, "nta": nta}
    coverage = {
        group + "_" + k: {"total": len(v), "with_context": sum(bool(x) for x in v.values())}
        for group, layers in data.items()
        for k, v in layers.items()
        if k != "wkb"
    }
    require(
        len(zcta["district"]) == 59 and len(zcta["cdta"]) == 71 and len(zcta["tract"]) == 2325,
        "Incomplete DCP layers",
    )
    body = json.dumps(data, sort_keys=True, separators=(",", ":")).encode()
    manifest = encode(
        dict(
            version=1,
            id=ID,
            edition=folder.name,
            source_sha256=digest((folder / "source.json").read_bytes()),
            index_sha256=digest(body),
            coverage=coverage,
            excluded_area_share=clipped,
            inputs={
                **{k: v[1] for k, v in ARCHIVES.items()},
                "parks": SOURCES["enfh-gkve"][2],
                "directory": REVIEWED,
                "roadbeds": DIGEST,
            },
        )
    )
    for name, raw in (("index.json", body), ("manifest.json", manifest)):
        path = folder / name
        if path.exists():
            require(path.read_bytes() == raw, "Do not replace an earlier edition")
        else:
            write(path, raw)
    write(
        ROOT / "accepted.json",
        encode({"edition": folder.name, "manifest_sha256": digest(manifest)}),
    )
    print(coverage, digest(body))


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=["acquire", "build"])
    parser.add_argument("edition")
    args = parser.parse_args()
    require(bool(re.fullmatch(r"\d{8}T\d{6}Z", args.edition)), "Use a UTC edition timestamp")
    folder = ROOT / args.edition
    if args.command == "acquire":
        acquire(folder)
    else:
        build(folder)


if __name__ == "__main__":
    main()
