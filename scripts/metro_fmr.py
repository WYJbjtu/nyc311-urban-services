"""NY HMFA benchmarks, separate from ZIP SAFMR. The notices fix valid-time bounds."""

import json
import re
from datetime import UTC, datetime
from pathlib import Path
from urllib.parse import urlencode

import httpx

from scripts import safmr
from scripts.rental_market import require

ROOT = safmr.ROOT.parent / "fmr"
ITEM = "12d2516901f947b5bb4da4e780e35f07"
SERVICE = "https://services.arcgis.com/VTyQ9soqVukalItT/arcgis/rest/services/Fair_Market_Rents/FeatureServer"
FIELDS = [f"FMR_{n}BDR" for n in range(5)]


def urls() -> dict[str, str]:
    query = SERVICE + "/0/query?"
    return {
        "item.json": f"https://www.arcgis.com/sharing/rest/content/items/{ITEM}?f=json",
        "table.json": SERVICE + "/0?f=json",
        "metro.json": query
        + urlencode(
            {
                "where": f"FMR_CODE = '{safmr.HMFA}'",
                "outFields": ",".join(["FMR_CODE", "FMR_AREANAME", *FIELDS]),
                "returnGeometry": "false",
                "f": "json",
            }
        ),
        "compare.geojson": query
        + urlencode(
            {
                "where": f"FMR_AREANAME = '{safmr.AREA}'",
                "outFields": "*",
                "returnGeometry": "false",
                "f": "geojson",
            }
        ),
        "after.json": SERVICE + "/0?f=json",
        "revised.html": safmr.sources()["2025-05345.html"],
    }


def vintage(item: dict, table: dict) -> None:
    require(
        item["id"] == ITEM
        and item["owner"] == "HUD.Official.Content"
        and item["access"] == "public"
        and item["url"] == SERVICE
        and "FY2026" in item["description"]
        and table["serviceItemId"] == ITEM
        and table["editingInfo"]["dataLastEditDate"] == 1759276162016,
        "Changed HUD FMR release; review notices before activation",
    )


def project(folder: Path) -> list[dict]:
    def load(name: str) -> dict:
        return json.loads((folder / name).read_bytes())

    table = load("table.json")
    vintage(load("item.json"), table)
    require(table["editingInfo"] == load("after.json")["editingInfo"], "FMR release moved")
    primary, control = load("metro.json"), load("compare.geojson")
    require(
        not primary.get("exceededTransferLimit") and not control.get("exceededTransferLimit"),
        "Incomplete FMR response",
    )
    (one,), (two,) = primary["features"], control["features"]
    record, other = one["attributes"], two["properties"]
    require(
        record["FMR_CODE"] == safmr.HMFA
        and record["FMR_AREANAME"] == safmr.AREA
        and all(other[k] == v for k, v in record.items()),
        "HUD HMFA mismatch",
    )
    current = [record[k] for k in FIELDS]
    require(all(type(v) is int and v > 0 for v in current), "Invalid FMR bedroom values")
    notice = (folder / "revised.html").read_text()
    require(
        "2025-05345" in notice and "revised FY 2025 FMRs are effective on April 28, 2025" in notice,
        "Unexpected FMR notice",
    )
    (line,) = [s for s in notice.splitlines() if s.startswith(safmr.AREA + ".")]
    prior = [int(n.replace(",", "")) for n in re.findall(r"\d,\d{3}", line)]
    # Transcribed independently from the NY row of 90 FR 14158-59; NOT FY25 original.
    require(prior == [2406, 2511, 2780, 3465, 3738], "Review FY25 revised values")
    return [
        {
            "year": 2025,
            "effective": "2025-04-28",
            "end": "2025-09-30",
            "release": "2025-03-28",
            "revision": "FY2025 revised NY HMFA (90 FR 14158)",
            "rents": prior,
        },
        {**safmr.VINTAGE, "rents": current},
    ]


def verify(folder: Path) -> dict:
    manifest = folder / "manifest.json"
    info = json.loads(manifest.read_bytes())
    require(info["edition"] == folder.name and info["area"] == safmr.HMFA, "Wrong FMR edition")
    for name, url in urls().items():
        rec = info["raw"][name]
        require(
            rec["url"] == url and rec["sha256"] == safmr.sha(folder / name), "Invalid FMR artifact"
        )
    data = folder / "metro-rents.json"
    require(
        safmr.sha(data) == info["sha256"] and project(folder) == json.loads(data.read_bytes()),
        "Wrong FMR projection",
    )
    return {
        "path": f"{folder.name}/{data.name}",
        "manifest": f"{folder.name}/{manifest.name}",
        "sha256": info["sha256"],
        "manifest_sha256": safmr.sha(manifest),
        "observed_at": max(r["observed_at"] for r in info["raw"].values()),
    }


def acquire(client: httpx.Client) -> dict:
    # Only the two reviewed releases are eligible. A different vintage is never relabeled.
    ROOT.mkdir(parents=True, mode=0o700, exist_ok=True)
    active = ROOT / "accepted.json"
    if active.exists():
        return json.loads(active.read_bytes())
    pending = ROOT / "pending.json"
    if not pending.exists():
        safmr.write(pending, {"edition": datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")})
    vintage = json.loads(pending.read_bytes())["edition"]
    require(bool(re.fullmatch(r"\d{8}T\d{6}Z", vintage)), "Unsafe edition")
    folder = ROOT / vintage
    folder.mkdir(mode=0o700, exist_ok=True)
    raw = {}
    for name, url in urls().items():
        receipt = folder / (name + ".receipt.json")
        data = folder / name
        if not receipt.exists():
            response = client.get(url)
            require(
                response.status_code == 200 and 0 < len(response.content) < 1_000_000,
                "FMR response not accepted",
            )
            if name != "revised.html":
                require("error" not in response.json(), "FMR query refused")
            data.write_bytes(response.content)
            safmr.write(
                receipt,
                {
                    "url": url,
                    "observed_at": datetime.now(UTC).isoformat(),
                    "bytes": len(response.content),
                    "sha256": safmr.sha(data),
                },
            )
        raw[name] = json.loads(receipt.read_bytes())
    safmr.write(folder / "metro-rents.json", project(folder))
    safmr.write(
        folder / "manifest.json",
        {
            "edition": vintage,
            "area": safmr.HMFA,
            "raw": raw,
            "sha256": safmr.sha(folder / "metro-rents.json"),
        },
    )
    pointer = verify(folder)
    safmr.write(active, pointer)
    pending.unlink(missing_ok=True)
    return pointer
