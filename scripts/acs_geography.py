"""Pin DCP's 25D geography; check local ACS coverage without reading NYC 311."""

import csv
import hashlib
import io
import json
import re
import time
import urllib.request
import zipfile
from collections import Counter, defaultdict
from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path

import shapefile
from shapely import Geometry, union_all
from shapely.geometry import shape

from backend.app.ai.acs_geography import CDTAS_SHA256
from backend.app.local_paths import DATA
from backend.app.schemas.geography import BOROUGHS, DISTRICTS
from backend.app.services.spatial_version import BOUNDARY, SPECIAL
from scripts.spatial_sources import EQ, FILES, PRJ

BASE = DATA / "ai"
OUT = BASE / "acs-geo"
RAW = OUT / "raw"
BYTES = "https://s-media.nyc.gov/agencies/dcp/assets/files/zip/data-tools/bytes/"
CATALOG = "https://data.cityofnewyork.us/api/views/xn3r-zk6y.json"
EQUIV_SHA = "d6198c6c9eda0bba8225f96688e6fce48b55ce8df600e80bb73d4d681ed8d4ce"
ARCHIVES = {
    **FILES,
    "cdta": (
        "community-district-tabulation-areas/nycdta2020",
        "8711c77be3ba54a90e7623afb90d99d3699aac845f6166a06940bf0a2535a819",
    ),
}
COUNTIES = ("061", "005", "047", "081", "085")
PREFIXES = ("MN", "BX", "BK", "QN", "SI")


def require(ok: bool, reason: str) -> None:
    if not ok:
        raise ValueError(reason)


def write(path: Path, data: bytes) -> None:
    temp = path.with_suffix(path.suffix + ".tmp")
    temp.write_bytes(data)
    temp.replace(path)


def encode(data: dict) -> bytes:
    return (json.dumps(data, sort_keys=True, ensure_ascii=False, indent=2) + "\n").encode()


def obtain(file: str, url: str, digest: str | None) -> dict:
    path = RAW / file
    receipt = RAW / (file + ".json")
    if file == "nycd_25d.zip" and (BASE / "weather/raw" / file).exists() and not path.exists():
        # Immutable local copy; don't fetch the same archive twice or mutate Phase 2A.
        cached = BASE / "weather/raw" / file
        write(path, cached.read_bytes())
        write(receipt, cached.with_suffix(".zip.json").read_bytes())
    if not path.exists():
        for attempt in range(1, 4):
            try:
                with urllib.request.urlopen(url, timeout=60) as response:
                    body = response.read(32 * 1024**2 + 1)
                    modified = response.headers.get("Last-Modified")
                break
            except OSError:
                if attempt == 3:
                    raise
                time.sleep(attempt)
        sha = hashlib.sha256(body).hexdigest()
        require(len(body) <= 32 * 1024**2 and digest in (None, sha), "Unexpected source bytes")
        write(
            receipt,
            encode(
                dict(
                    file=file,
                    url=url,
                    retrieved=datetime.now(UTC).isoformat(),
                    attempts=attempt,
                    bytes=len(body),
                    sha256=sha,
                    last_modified=modified,
                )
            ),
        )
        write(path, body)
    meta = json.loads(receipt.read_bytes())
    sha = hashlib.sha256(path.read_bytes()).hexdigest()
    require(
        meta["url"] == url
        and meta["sha256"] == sha
        and digest in (None, sha)
        and path.stat().st_size == meta["bytes"],
        "Source checksum or provenance mismatch",
    )
    return meta


def sources() -> list[dict]:
    RAW.mkdir(parents=True, exist_ok=True)
    receipts = [obtain("xn3r-zk6y.json", CATALOG, None), obtain("equiv.csv", EQ, EQUIV_SHA)]
    metadata = json.loads((RAW / "xn3r-zk6y.json").read_bytes())
    require(
        metadata["id"] == "xn3r-zk6y"
        and metadata["provenance"] == "official"
        and "Department of City Planning" in metadata["attribution"],
        "Not DCP metadata",
    )
    for stem, sha in ARCHIVES.values():
        path = stem + "_25d.zip"
        receipts.append(obtain(Path(path).name, BYTES + path, sha))
    return receipts


def shapes(kind: str) -> Iterator[tuple[dict, Geometry]]:
    stem = Path(ARCHIVES[kind][0]).name
    with zipfile.ZipFile(RAW / (stem + "_25d.zip")) as z:
        prefix = f"{stem}_25d/{stem}."
        require(hashlib.sha256(z.read(prefix + "prj")).hexdigest() == PRJ, "Unexpected CRS")
        require(b"<resEd>25D<" in z.read(prefix + "shp.xml"), "Unexpected DCP release")
        with shapefile.Reader(
            **{ext: io.BytesIO(z.read(prefix + ext)) for ext in ("shp", "shx", "dbf")},
            encoding="cp1252",
        ) as reader:
            for f in reader.iterShapeRecords():
                geom = shape(f.shape.__geo_interface__)
                require(geom.is_valid and geom.area > 0, "Invalid area")
                yield f.record.as_dict(), geom


def crosswalk() -> dict[str, tuple[str, str]]:
    rows = {}
    with (RAW / "equiv.csv").open() as f:
        for row in csv.DictReader(f):
            geoid = row["geoid"]
            require(
                geoid not in rows
                and bool(re.fullmatch(r"36\d{9}", geoid))
                and geoid[2:5] in COUNTIES,
                "Unexpected or duplicate tract",
            )
            rows[geoid] = row["ntacode"], row["cdtacode"]
    require(len(rows) == 2327, "Incomplete equivalency table")
    return rows


def validate(eq: dict[str, tuple[str, str]]) -> tuple[dict, dict]:
    ntas = {}
    for r, _ in shapes("nta"):
        key = r["NTA2020"]
        require(key not in ntas and (key in SPECIAL) == (r["NTAType"] != "0"), "NTA register")
        ntas[key] = r["CDTA2020"]
    require(len(ntas) == 262 and SPECIAL <= ntas.keys(), "NTA coverage")
    members = defaultdict(list)
    for geoid, (nta, cdta) in eq.items():
        require(ntas.get(nta) == cdta, "NTA/CDTA link")
        members[cdta].append(geoid)
    land = set()
    parts = defaultdict(list)
    for r, geom in shapes("tract"):
        key = r["GEOID"]
        require(
            key not in land
            and eq.get(key) == (r["NTA2020"], r["CDTA2020"])
            and key[2:5] == COUNTIES[int(r["BoroCode"]) - 1]
            and key[5:] == r["CT2020"],
            "Tract mismatch",
        )
        parts[r["CDTA2020"]].append(geom)
        land.add(key)
    require(len(land) == 2325, "Incomplete shoreline tract coverage")
    cds = {}
    for r, geom in shapes("district"):
        require(r["BoroCD"] not in cds, "Duplicate district")
        cds[r["BoroCD"]] = geom
    records, audits = {}, {}
    for r, geom in shapes("cdta"):
        key, name = r["CDTA2020"], r["CDTAName"]
        b = r["BoroCode"] - 1
        regular = r["CDTAType"] == "0"
        code = r["BoroCode"] * 100 + int(key[2:])
        require(
            key not in records
            and key.startswith(PREFIXES[b])
            and name.startswith(key + " ")
            and r["BoroName"].upper() == BOROUGHS[b]
            and r["CountyFIPS"] == COUNTIES[b]
            and code in cds
            and regular == (code in DISTRICTS)
            and (f"(CD {code % 100} " if regular else f"(JIA {code % 100} ") in name,
            "CDTA register mismatch",
        )
        tracts = sorted(members[key])
        records[key] = {"name": name, "district": code if regular else None, "tracts": tracts}
        # This validates the crosswalk geometrically; it does not allocate counts by area.
        delta = geom.symmetric_difference(union_all(parts[key])).area
        require(delta <= geom.area * 1e-6, "CDTA and mapped tract union disagree by >1 ppm")
        audits[key] = {
            "tracts": len(tracts),
            "county_counts": dict(Counter(g[:5] for g in tracts)),
            "tract_union_diff_sqft": round(delta, 3),
            "cd_jaccard": round(geom.intersection(cds[code]).area / geom.union(cds[code]).area, 8),
        }
    require(
        len(cds) == len(records) == 71
        and records.keys() == members.keys() == parts.keys()
        and {r["district"] for r in records.values()} == {None, *DISTRICTS},
        "CDTA coverage",
    )
    require(
        {k for k, v in audits.items() if len(v["county_counts"]) > 1} == {"BX08", "QN01"},
        "Cross-borough relationships changed",
    )
    return records, {"areas": audits, "unmapped_in_shoreline": sorted(eq.keys() - land)}


def compare_acs(geoids: set[str]) -> dict | None:
    # Independent of the ACS loader. Compare each retained official table, not just the index.
    raw = BASE / "acs/raw"
    if not raw.exists():
        return None
    source = raw / "Geos20245YR.txt"
    tables = sorted(raw.glob("acsdt5y2024-b*.dat"))
    require(len(tables) == 11, "Run after the 11 approved tables have arrived")
    hashes = {}
    expected = {"1400000US" + g for g in geoids}
    for path in [source, *tables]:
        sha = hashlib.sha256(path.read_bytes()).hexdigest()
        receipt = json.loads((raw / (path.name + ".json")).read_bytes())
        require(receipt["sha256"] == sha, "ACS raw signature mismatch")
        hashes[path.name] = sha
        with path.open() as f:
            ids = []
            for row in csv.DictReader(f, delimiter="|"):
                if not row["GEO_ID"].startswith("1400000US"):
                    continue
                if path == source:
                    key = row["STATE"] + row["COUNTY"] + row["TRACT"]
                    require(
                        row["GEO_ID"] == "1400000US" + key == "1400000US" + row["TL_GEO_ID"],
                        "Census tract identifiers disagree",
                    )
                ids.append(row["GEO_ID"])
        require(
            len(ids) == len(expected) and set(ids) == expected,
            f"ACS tract roster differs from DCP: {path.name}",
        )
    return {"source_sha256": hashes, "matched_tracts": len(expected)}


def main() -> None:
    receipts = sources()
    eq = crosswalk()
    records, checks = validate(eq)
    checks["acs"] = compare_acs(set(eq))
    data = encode(records)
    sha = hashlib.sha256(data).hexdigest()
    require(sha == CDTAS_SHA256, "Unexpected CDTA membership digest")
    write(OUT / "cdtas.json", data)
    write(
        OUT / "accepted.json",
        encode({"edition": BOUNDARY, "cdtas_sha256": sha, "sources": receipts, **checks}),
    )
    print(sha, len(eq), "tracts;", len(records), "CDTAs; ACS:", checks["acs"])


if __name__ == "__main__":
    main()
