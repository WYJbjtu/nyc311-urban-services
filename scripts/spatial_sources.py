"""Pinned, geography-only DCP archives. No request acquisition or client input."""

import csv
import hashlib
import io
import json
import urllib.request
import zipfile
from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path

import shapefile

from backend.app.db.migration_target import ROOT
from backend.app.services.spatial_version import SPECIAL

CACHE = ROOT / ".local/neighborhood"
FILES = {
    "nta": (
        "neighborhood-tabulation-areas/nynta2020",
        "3927c5607e2091526ae14d3a36777c2810a879ec6a35e29b945212a5a81df21f",
    ),
    "tract": (
        "census-tracts/nyct2020",
        "decee86d1b411f6b507002d2ffba1b1a707fdeaf9cf0bab126ef5f52c3874920",
    ),
    "district": (
        "community-districts/nycd",
        "0f93d99d447aa471c9849cdddbc7d4444a0bc72a96b1b83ae571339092fa66c5",
    ),
}
EQ = "https://data.cityofnewyork.us/resource/hm78-6dwm.csv?%24limit=5000&%24select=geoid%2Cntacode%2Ccdtacode&%24order=geoid"
PRJ = "496a9166511a534dc8eff570dac27cdc91c817fe605e463b7ca70b25e94fbfd9"


def pinned(name: str, url: str, digest: str) -> Path:
    CACHE.mkdir(parents=True, exist_ok=True)
    path = CACHE / name
    if not path.exists():
        with urllib.request.urlopen(url, timeout=60) as response:
            body = response.read(32 * 1024**2 + 1)
        if hashlib.sha256(body).hexdigest() != digest:
            raise ValueError("Unexpected geographic source bytes")
        path.write_bytes(body)
    if hashlib.sha256(path.read_bytes()).hexdigest() != digest:
        raise ValueError("Unexpected cached geographic source bytes")
    print(url, digest, datetime.fromtimestamp(path.stat().st_mtime, UTC).isoformat(), flush=True)
    return path


def polygons() -> Iterator[dict]:
    with pinned(
        "equiv.csv", EQ, "d6198c6c9eda0bba8225f96688e6fce48b55ce8df600e80bb73d4d681ed8d4ce"
    ).open() as stream:
        eq = {r["geoid"]: (r["ntacode"], r["cdtacode"]) for r in csv.DictReader(stream)}
    for kind, (stem, digest) in FILES.items():
        url = (
            "https://s-media.nyc.gov/agencies/dcp/assets/files/zip/data-tools/bytes/"
            + stem
            + "_25d.zip"
        )
        base = stem.split("/")[-1]
        with zipfile.ZipFile(pinned(base + "_25d.zip", url, digest)) as z:
            prefix = base + "_25d/" + base + "."
            if hashlib.sha256(z.read(prefix + "prj")).hexdigest() != PRJ:
                raise ValueError("Not the reviewed EPSG:2263 definition")
            with shapefile.Reader(
                **{ext: io.BytesIO(z.read(prefix + ext)) for ext in ("shx", "shp", "dbf")},
                encoding="cp1252",
            ) as reader:
                for feature in reader.iterShapeRecords():
                    r = feature.record.as_dict()
                    if kind == "tract":
                        code, name, b = r["GEOID"], r["CTLabel"], r["BoroName"]
                        if eq.get(code) != (r["NTA2020"], r["CDTA2020"]):
                            raise ValueError("Tract crosswalk mismatch")
                    elif kind == "nta":
                        code, name, b = r["NTA2020"], r["NTAName"], r["BoroName"]
                        if (code in SPECIAL) != (r["NTAType"] != "0"):
                            raise ValueError("Neighborhood disclosure register mismatch")
                    else:
                        code, name, b = str(r["BoroCD"]), str(r["BoroCD"]), ""
                    yield dict(
                        kind=kind,
                        code=code,
                        name=name,
                        borough=b.upper(),
                        parent=r.get("NTA2020"),
                        shape=json.dumps(feature.shape.__geo_interface__),
                    )
