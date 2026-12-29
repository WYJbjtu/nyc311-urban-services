"""Snapshot the HUD public SAFMR table, not a PHA schedule or a listing feed.

Only the reviewed New York HMFA vintage below is accepted. A new ArcGIS vintage
requires reviewing its notice, geography and any local revisions before use.
"""

import argparse
import hashlib
import json
import re
from datetime import UTC, datetime
from pathlib import Path
from urllib.parse import urlencode

import httpx

from backend.app.local_paths import DATA

ROOT = DATA / "ai/safmr"
ITEM = "6458c67bad2a4cc7aa97514ef7ba8a0e"
SERVICE = (
    "https://services.arcgis.com/VTyQ9soqVukalItT/arcgis/rest/services/"
    "HUD_PDR_Small_Area_Fair_Market_Rents/FeatureServer"
)
NYC = "https://data.cityofnewyork.us"
HMFA = "METRO35620MM5600"
AREA = "New York, NY HUD Metro FMR Area"
RENT_FIELDS = [f"SAFMR_{i}BR" for i in range(5)]
FIELDS = ["ID", "HUD_CODE", "FMR_NAME", *RENT_FIELDS]
# Publication dates are Federal Register dates, not ArcGIS timestamps.
NOTICES = {
    "2024-18002": ("2024-08-14", "FY25 general schedule; reevaluation caveat"),
    "2025-05345": ("2025-03-28", "FY25 New York revised 2025-04-28, including SAFMR"),
    "2025-16060": ("2025-08-22", "FY26 general schedule effective 2025-10-01"),
    "2025-18221": ("2025-09-19", "FY26 extension and Honolulu correction, not New York"),
    "2026-07741": ("2026-04-21", "FY26 revision 2026-05-21 in seven other areas"),
    "2026-17891": ("2026-09-01", "FY27 general schedule 2026-10-01; reevaluation caveat"),
}
VINTAGE = {
    "year": 2026,
    "release": NOTICES["2025-16060"][0],
    "effective": "2025-10-01",
    "end": "2026-09-30",
    "revision": "FY2026 original NY HMFA (90 FR 41096)",
}


def sources() -> dict[str, str]:
    query = SERVICE + "/1/query?"
    return {
        "item.json": f"https://www.arcgis.com/sharing/rest/content/items/{ITEM}?f=json",
        "table.json": SERVICE + "/1?f=json",
        "metro.json": query
        + urlencode(
            {
                "where": f"HUD_CODE = '{HMFA}'",
                "outFields": ",".join(FIELDS),
                "orderByFields": "ID",
                "f": "json",
            }
        ),
        # A separate extraction by area name in GeoJSON, not the JSON projection above.
        "crosscheck.geojson": query
        + urlencode(
            {
                "where": f"FMR_NAME = '{AREA}'",
                "outFields": "*",
                "orderByFields": "OBJECTID",
                "f": "geojson",
            }
        ),
        "after.json": SERVICE + "/1?f=json",
        "pluto.json": NYC
        + "/resource/64uk-42ks.json?"
        + urlencode(
            {
                "$select": "zipcode,count(*) as lots",
                "$group": "zipcode",
                "$order": "zipcode",
                "$limit": "1000",
            }
        ),
        "zcta.json": NYC
        + "/resource/35j5-n34v.json?"
        + urlencode(
            {
                "$select": "zcta5",
                "$order": "zcta5",
                "$limit": "1000",
            }
        ),
        **{
            f"{doc}.html": f"https://www.govinfo.gov/content/pkg/FR-{date}/html/{doc}.htm"
            for doc, (date, _) in NOTICES.items()
        },
    }


def sha(file: Path) -> str:
    return hashlib.sha256(file.read_bytes()).hexdigest()


def write(file: Path, data: dict | list) -> None:
    temp = file.with_suffix(".part")
    temp.write_text(json.dumps(data, sort_keys=True, indent=2) + "\n")
    temp.replace(file)


def check_vintage(item: dict, table: dict, after: dict) -> None:
    if (
        item["id"] != ITEM
        or item["owner"] != "HUD.Official.Content"
        or item["access"] != "public"
        or item["url"] != SERVICE
        or "Fiscal Year 2026" not in item["description"]
        or table["serviceItemId"] != ITEM
        or table["name"] != "SAFMR_table"
        or table["editingInfo"]["dataLastEditDate"] != 1759280057158
        or table["editingInfo"] != after["editingInfo"]
        or table["relationships"][0]["keyField"] != "ID"
    ):
        raise ValueError("Unreviewed HUD vintage or geography; do not reuse FY26 dates")
    types = {field["name"]: field["type"] for field in table["fields"]}
    for key in FIELDS:
        if types[key] != ("esriFieldTypeDouble" if key in RENT_FIELDS else "esriFieldTypeString"):
            raise ValueError("Changed field: " + key)


def codes(rows: list[dict], field: str) -> set[str]:
    # PLUTO includes a group of unlocated lots with no ZIP code.
    values = [r[field] for r in rows if field in r]
    if (
        not 0 < len(rows) < 1000
        or len(set(values)) != len(values)
        or len(values) < len(rows) - int(field == "zipcode")
        or any(not re.fullmatch(r"[0-9]{5}", z) for z in values)
    ):
        raise ValueError("Incomplete, duplicate or malformed NYC geography")
    return set(values)


def project(source: dict, postal: set[str], proxies: set[str]) -> list[dict]:
    if source.get("exceededTransferLimit") or [c["name"] for c in source["fields"]] != FIELDS:
        raise ValueError("Partial or changed SAFMR projection")
    rows = []
    seen = set()
    for feature in source["features"]:
        a = feature["attributes"]
        z = a["ID"]
        if (
            set(a) != set(FIELDS)
            or a["HUD_CODE"] != HMFA
            or a["FMR_NAME"] != AREA
            or not re.fullmatch(r"[0-9]{5}", z)
            or z in seen
        ):
            raise ValueError("Duplicate or invalid HUD area/ZIP")
        seen.add(z)
        rents = [a[k] for k in RENT_FIELDS]
        if any(x is not None and (type(x) is not int or x <= 0) for x in rents):
            raise ValueError("Expected positive whole dollars or missing")
        if z in postal or z in proxies:
            rows.append({"zip": z, **VINTAGE, "rents": rents})
    return sorted(rows, key=lambda r: r["zip"])


def crosscheck(records: list[dict], geo: dict, eligible: set[str]) -> None:
    # Independently parse the full-schema response including the 90/110% distractors.
    if geo["type"] != "FeatureCollection" or geo.get("exceededTransferLimit"):
        raise ValueError("Truncated reference extraction")
    expected = {}
    for feature in geo["features"]:
        row = feature["properties"]
        if row["ID"] in expected or row["HUD_CODE"] != HMFA:
            raise ValueError("Duplicate or mismatched cross-check region")
        expected[row["ID"]] = [row[k] for k in sorted(row) if re.fullmatch("SAFMR_[0-4]BR", k)]
    if len(expected) != 410 or {r["zip"]: r["rents"] for r in records} != {
        z: rents for z, rents in expected.items() if z in eligible
    }:
        raise ValueError("HUD GeoJSON cross-check failed")


def derive(folder: Path) -> tuple[list[dict], dict]:
    def load(name: str) -> dict | list:
        return json.loads((folder / name).read_bytes())

    check_vintage(load("item.json"), load("table.json"), load("after.json"))
    for doc in NOTICES:
        text = (folder / f"{doc}.html").read_text()
        if doc not in text or "Fair Market Rents" not in text:
            raise ValueError("Unexpected Federal Register notice")
    postal = codes(load("pluto.json"), "zipcode")
    proxies = codes(load("zcta.json"), "zcta5")
    metro = load("metro.json")
    if len(metro["features"]) != 410 or min(len(postal), len(proxies)) < 200:
        raise ValueError("Unreviewed geography coverage")
    result = project(metro, postal, proxies)
    crosscheck(result, load("crosscheck.geojson"), postal | proxies)
    keep = {r["zip"] for r in result}
    missing = [sum(r["rents"][b] is None for r in result) for b in range(5)]
    return result, {
        "metric": "HUD Small Area Fair Market Rent; gross USD/month, not a payment standard",
        "bedrooms": [0, 1, 2, 3, 4],
        "vintage": VINTAGE,
        "notices": NOTICES,
        "area": AREA,
        "area_id": HMFA,
        "metro_rows": len(metro["features"]),
        "nyc_rows": len(keep),
        "missing_by_bedroom": missing,
        "postal_on_city_tax_lot": len(postal & keep),
        "zcta_proxy_only": sorted(keep - postal),
        "no_hmfa_match": sorted((postal | proxies) - keep),
    }


def verify(folder: Path) -> dict:
    manifest = folder / "manifest.json"
    info = json.loads(manifest.read_bytes())
    if info["schema_version"] != 1 or info["edition"] != folder.name:
        raise ValueError("Edition mismatch")
    for name, url in sources().items():
        entry = info["raw"][name]
        if url != entry["url"] or sha(folder / name) != entry["sha256"]:
            raise ValueError("Unverified artifact: " + name)
    result, coverage = derive(folder)
    data = folder / "nyc.json"
    if (
        info["coverage"] != json.loads(json.dumps(coverage))
        or result != json.loads(data.read_bytes())
        or sha(data) != info["sha256"]
    ):
        raise ValueError("SAFMR projection mismatch")
    return {
        "path": f"{folder.name}/nyc.json",
        "manifest": f"{folder.name}/manifest.json",
        "manifest_sha256": sha(manifest),
        "sha256": sha(data),
        "observed_at": info["raw"]["metro.json"]["observed_at"],
    }


def acquire(folder: Path) -> None:
    if (folder / "manifest.json").exists():
        verify(folder)
        return
    folder.mkdir(mode=0o700, parents=True, exist_ok=False)
    raw = {}
    with httpx.Client(timeout=30) as client:
        for name, url in sources().items():
            response = client.get(url)
            response.raise_for_status()
            if response.status_code != 200 or not response.content:
                raise ValueError("Source not available: " + name)
            (folder / name).write_bytes(response.content)
            raw[name] = {
                "url": url,
                "observed_at": datetime.now(UTC).isoformat(timespec="seconds"),
                "last_modified": response.headers.get("last-modified"),
                "sha256": sha(folder / name),
                "bytes": len(response.content),
                "wire_body_bytes": response.num_bytes_downloaded,
            }
    records, coverage = derive(folder)
    write(folder / "nyc.json", records)
    write(
        folder / "manifest.json",
        {
            "schema_version": 1,
            "edition": folder.name,
            "coverage": coverage,
            "sha256": sha(folder / "nyc.json"),
            "raw": raw,
        },
    )


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("acquire", "verify", "accept"))
    parser.add_argument("edition", help="unique UTC batch label YYYYMMDDTHHMMSSZ")
    args = parser.parse_args()
    if not re.fullmatch(r"[0-9]{8}T[0-9]{6}Z", args.edition):
        parser.error("Use a UTC batch label")
    folder = ROOT / args.edition
    if args.action == "acquire":
        acquire(folder)
    receipt = verify(folder)
    if args.action == "accept":
        write(ROOT / "accepted.json", receipt)
    print(json.dumps(receipt, indent=2))


if __name__ == "__main__":
    main()
