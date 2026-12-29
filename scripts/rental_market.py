"""Build a local rental market edition offline, or explicitly download seven public aggregates.

Review docs/ai-research/phase2d-market.md before downloading. No scraping, URL discovery,
background refresh or redirects. Downloading never accepts an edition.
"""

import argparse
import calendar
import csv
import hashlib
import io
import json
import math
import os
import re
import shutil
from datetime import UTC, date, datetime
from email.utils import parsedate_to_datetime
from pathlib import Path
from tempfile import NamedTemporaryFile
from zipfile import ZipFile, is_zipfile

import httpx

from backend.app.local_paths import DATA
from backend.app.schemas.geography import BOROUGHS

ROOT = DATA / "ai/market"
DASHBOARD = "https://streeteasy-market-data-download.s3.amazonaws.com/rentals/"
RESEARCH = "https://files.zillowstatic.com/research/public_csvs/zori/"
PACKS = {"All": None, "Studio": 0, "OneBd": 1, "TwoBd": 2}
STREET_FILES = {
    pack: (
        DASHBOARD + pack + ".zip",
        f"rentals-{pack}.zip",
        "street" if pack == "All" else pack.lower(),
    )
    for pack in PACKS
}
ZORI_SUFFIX = "_zori_uc_sfrcondomfr_sm_month.csv"
ZORI_FILES = {
    kind: (RESEARCH + kind + ZORI_SUFFIX, kind + ZORI_SUFFIX, kind.lower())
    for kind in ("City", "County", "Zip")
}
METRICS = {
    "medianAskingRent": "asking",
    "rentalInventory": "inventory",
    "discountShare": "discount_pct",
}
COUNTIES = {
    "Bronx County": ("005", "BRONX"),
    "Kings County": ("047", "BROOKLYN"),
    "New York County": ("061", "MANHATTAN"),
    "Queens County": ("081", "QUEENS"),
    "Richmond County": ("085", "STATEN ISLAND"),
}
DESCRIPTION = {
    "asking": "StreetEasy monthly median asking rent of listings available during month, USD/month",
    "inventory": "StreetEasy rental listings available at any point in month, listings",
    "discount_pct": "StreetEasy share of active rental listings with a rent cut in month, %",
    "zori": "Zillow Research ZORI, all homes incl multifamily, smoothed repeat rent, USD/month",
}


def require(ok: bool, why: str) -> None:
    if not ok:
        raise ValueError(why)


def sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def encode(obj: object) -> bytes:
    return (json.dumps(obj, allow_nan=False, sort_keys=True, ensure_ascii=False) + "\n").encode()


def persist(path: Path, data: bytes) -> None:
    if path.exists():
        require(path.read_bytes() == data, f"Changed {path.name}: start a new dated edition")
    else:
        # Never leave a half-written projection with its final immutable name on restart.
        with NamedTemporaryFile(dir=path.parent, prefix=".building-") as f:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
            os.link(f.name, path)


def receipt_dates(headers: bytes) -> dict[str, datetime]:
    lines = headers.decode("latin-1").splitlines()
    require(lines[0].split()[1] == "200", "Not a successful download")
    dates = {}
    for key in ("date", "last-modified"):
        (line,) = [s for s in lines if s.lower().startswith(key + ":")]
        dates[key] = parsedate_to_datetime(line.partition(":")[2].strip()).astimezone(UTC)
    require(dates["last-modified"] <= dates["date"] <= datetime.now(UTC), "Check receipt times")
    return dates


def read_download(response: httpx.Response, archive: bool) -> tuple[bytes, bytes]:
    require(response.status_code == 200, f"Download refused: HTTP {response.status_code}")
    h = response.headers
    media = h.get("content-type", "").partition(";")[0].strip().lower()
    require(
        media in {"application/octet-stream", "application/zip" if archive else "text/csv"}
        and "cf-mitigated" not in h
        and "x-amzn-waf-action" not in h
        and h.get("content-encoding", "identity").lower() == "identity"
        and "transfer-encoding" not in h,
        "Challenge or unexpected response type",
    )
    declared = h.get("content-length", "")
    limit = 2_000_000 if archive else 16_000_000
    length = int(declared) if declared.isdecimal() else 0
    require(0 < length <= limit, "Missing or excessive Content-Length")
    # Only source timestamps and the optional release validator; never cookies.
    lines = [f"{response.http_version} 200"]
    if h.get("etag"):
        lines.append(f"ETag: {h['etag']}")
    for field in ("Date", "Last-Modified"):
        (value,) = h.get_list(field)
        lines.append(f"{field}: {value}")
    headers = ("\r\n".join(lines) + "\r\n\r\n").encode("ascii")
    receipt_dates(headers)
    data = bytearray()
    for chunk in response.iter_raw():
        require(len(data) + len(chunk) <= length, "Excess data")
        data.extend(chunk)
    require(len(data) == length, "Truncated download")
    if archive:
        require(data.startswith(b"PK\x03\x04") and is_zipfile(io.BytesIO(data)), "Expected ZIP")
    else:
        prefix = b"RegionID,SizeRank,RegionName,RegionType,StateName,State,"
        require(data.startswith((prefix, b"\xef\xbb\xbf" + prefix)), "Expected ZORI CSV")
    return bytes(data), headers


def download(root: Path = ROOT) -> str:
    vintage = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
    folder = root / vintage
    folder.mkdir(mode=0o700, parents=True, exist_ok=False)
    try:
        for url, filename, receipt in (*STREET_FILES.values(), *ZORI_FILES.values()):
            with httpx.stream(
                "GET",
                url,
                headers={"Accept-Encoding": "identity"},
                timeout=30,
                verify=True,
                trust_env=False,
                follow_redirects=False,
            ) as response:
                raw, headers = read_download(response, filename.endswith(".zip"))
            persist(folder / filename, raw)
            persist(folder / f"{receipt}.headers", headers)
    except BaseException:
        # Only this invocation's exclusively created, incomplete edition.
        shutil.rmtree(folder)
        raise
    return vintage


def source(folder: Path, url: str, filename: str, receipt: str) -> tuple[bytes, dict]:
    raw = (folder / filename).read_bytes()
    headers = (folder / f"{receipt}.headers").read_bytes()
    dates = receipt_dates(headers)
    return raw, {
        "url": url,
        "file": filename,
        "bytes": len(raw),
        "sha256": sha(raw),
        "headers": receipt + ".headers",
        "headers_sha256": sha(headers),
        "observed_at": dates["date"].isoformat(),
        "last_modified": dates["last-modified"].isoformat(),
        "release": None,  # Neither HTTP Last-Modified nor an observation month is release time.
    }


def member(archive: ZipFile, name: str) -> bytes:
    (item,) = [m for m in archive.infolist() if m.filename == name]
    require(0 < item.file_size < 20_000_000, "Unexpected member size")
    return archive.read(item)


def columns(header: list[str], keys: list[str], zori: bool) -> list[str]:
    require(header[: len(keys)] == keys, "Changed region schema")
    dates = header[len(keys) :]
    months = []
    for text in dates:
        month = text[:7]
        first = date.fromisoformat(month + "-01")
        last = calendar.monthrange(first.year, first.month)[1]
        require(text == (f"{month}-{last}" if zori else month), "Wrong observation grain")
        if months:
            previous = date.fromisoformat(months[-1] + "-01")
            require(28 <= (first - previous).days <= 31, "Duplicate, missing or unordered month")
        months.append(month)
    require("2025-01" in months, "Missing start of research window")
    return months[months.index("2025-01") :]


def values(row: list[str], months: list[str], metric: str) -> dict[str, float | None]:
    output = {}
    for period, text in zip(months, row[-len(months) :], strict=True):
        if text == "":
            output[period] = None
            continue
        v = float(text)
        require(math.isfinite(v) and v >= 0, "Invalid value")
        if metric == "discount_pct":
            require(v <= 1, "Expected share not percent")
            v *= 100
        elif metric == "inventory":
            require(v.is_integer(), "Expected listing count")
        else:
            require(v > 0, "Nonpositive rent")
        output[period] = v
    return output


def streeteasy(raw: bytes, pack: str, info: dict) -> list[dict]:
    result = []
    info["members"] = {}
    with ZipFile(io.BytesIO(raw)) as outer:
        for stem, metric in METRICS.items():
            base = f"{stem}_{pack}"
            with ZipFile(io.BytesIO(member(outer, base + ".zip"))) as inner:
                data = member(inner, base + ".csv")
            info["members"][base] = sha(data)
            rows = csv.reader(io.StringIO(data.decode("utf-8-sig")), strict=True)
            header = next(rows)
            months = columns(header, ["areaName", "Borough", "areaType"], False)
            for row in rows:
                require(len(row) == len(header), "Ragged StreetEasy row")
                name, parent, level = row[:3]
                borough = parent.upper() or None
                require(bool(name) and name.strip() == name and len(name) < 100, "Bad label")
                if level == "city":
                    require(name == "NYC" and not borough, "Invalid city")
                else:
                    require(
                        level in {"borough", "neighborhood"} and borough in BOROUGHS, "Bad area"
                    )
                    if level == "borough":
                        require(parent == name, "Borough mismatch")
                # Provider publishes only this tuple, not a numeric region identifier.
                result.append(
                    {
                        "region_id": f"streeteasy:{level}:{parent}:{name}",
                        "level": level,
                        "label": borough if level == "borough" else name,
                        "borough": borough,
                        "metric": metric,
                        "bedrooms": PACKS[pack],
                        "values": values(row, months, metric),
                    }
                )
    return result


def zillow(raw: bytes, kind: str) -> list[dict]:
    result = []
    keys = ["RegionID", "SizeRank", "RegionName", "RegionType", "StateName", "State"]
    keys += {
        "City": ["Metro", "CountyName"],
        "County": ["Metro", "StateCodeFIPS", "MunicipalCodeFIPS"],
        "Zip": ["City", "Metro", "CountyName"],
    }[kind]
    rows = csv.reader(io.StringIO(raw.decode("utf-8-sig")), strict=True)
    header = next(rows)
    months = columns(header, keys, True)
    for row in rows:
        require(len(row) == len(header) and row[3] == kind.lower(), "Wrong ZORI geography")
        if row[5] != "NY":
            continue
        require(row[4] == "NY" and row[0].isdigit(), "Unexpected region identity")
        name, level, borough = row[2], row[3], None
        if kind == "City":
            if name != "New York":
                continue
            require(row[0] == "6181", "Verify New York city ID")
            name = "NYC"  # City row, not metro, and not the representative CountyName.
        elif kind == "County":
            if name not in COUNTIES:
                continue
            code, borough = COUNTIES[name]
            require(row[7:9] == ["36", code], "County name and FIPS disagree")
            level, name = "borough", borough
        else:
            if row[6] != "New York" and row[8] not in COUNTIES:
                continue
            require(row[6] == "New York" and row[8] in COUNTIES, "Check NYC ZIP scope")
            require(bool(re.fullmatch(r"\d{5}", name)), "Bad ZIP label")
            borough = COUNTIES[row[8]][1]
        result.append(
            {
                "region_id": "zillow:" + row[0],
                "level": level,
                "label": name,
                "borough": borough,
                "metric": "zori",
                "bedrooms": None,
                "values": values(row, months, "zori"),
            }
        )
    return result


def validate(records: list[dict]) -> dict:
    coverage, seen, region_keys, labels = {}, set(), {}, {}
    for r in records:
        metric, br, rid = r["metric"], r["bedrooms"], r["region_id"]
        key = (metric, br, rid)
        require(key not in seen, "Duplicate series")
        seen.add(key)
        name = (r["level"], r["borough"], r["label"])
        require(region_keys.setdefault(rid, name) == name, "Region ID collision")
        require(labels.setdefault((metric, name), rid) == rid, "Ambiguous label")
        valid = [m for m, v in r["values"].items() if v is not None]
        if r["level"] in {"city", "borough"}:
            require(bool(valid), "Empty city/borough series; review provider release")
        summary = coverage.setdefault(
            f"{metric}:{br if br is not None else 'all'}",
            {
                "present": 0,
                "missing": 0,
                "regions": {},
                "latest": None,
            },
        )
        summary["present"] += len(valid)
        summary["missing"] += len(r["values"]) - len(valid)
        summary["regions"][rid] = {
            "first": min(valid, default=None),
            "latest": max(valid, default=None),
            "n": len(valid),
        }
        if valid:
            summary["latest"] = max(summary["latest"] or "", max(valid))
    for metric in DESCRIPTION:
        rows = [r for r in records if r["metric"] == metric]
        require({r["label"] for r in rows if r["level"] == "borough"} == set(BOROUGHS), "Boroughs")
        require(any(r["level"] == "city" for r in rows), "Missing NYC series")
        require(any(r["level"] in {"neighborhood", "zip"} for r in rows), "Missing local series")
    for rid in region_keys:
        if rid.startswith("streeteasy:"):
            require(
                all((m, b, rid) in seen for m in METRICS.values() for b in PACKS.values()),
                "Inconsistent StreetEasy region coverage; review new edition",
            )
    return coverage


def build(vintage: str, root: Path = ROOT, *, activate: bool = True) -> dict:
    require(bool(re.fullmatch(r"\d{8}T\d{6}Z", vintage)), "Use UTC edition ID")
    folder = root / vintage
    records, sources = [], []
    for pack, spec in STREET_FILES.items():
        raw, info = source(folder, *spec)
        records.extend(streeteasy(raw, pack, info))
        sources.append(info)
    for kind, spec in ZORI_FILES.items():
        raw, info = source(folder, *spec)
        records.extend(zillow(raw, kind))
        sources.append(info)
    coverage = validate(records)
    for source_group in (sources[:4], sources[4:]):
        require(
            len({s["last_modified"][:10] for s in source_group}) == 1,
            "Mixed modification dates: review the provider vintage",
        )
    require(
        len({tuple(r["values"]) for r in records if r["metric"] != "zori"}) == 1,
        "Inconsistent StreetEasy month axes",
    )
    data = encode(records)
    manifest = encode(
        {
            "schema": 1,
            "edition": vintage,
            "files": sources,
            "metrics": DESCRIPTION,
            "attribution": "StreetEasy · Data Provided by Zillow Group.",
            "missing": "Blank is unknown. Published zero inventory is zero. No forward fill.",
            "coverage": coverage,
            "sha256": sha(data),
        }
    )
    persist(folder / "market.json", data)
    persist(folder / "manifest.json", manifest)
    receipt = {
        "path": f"{vintage}/market.json",
        "sha256": sha(data),
        "manifest": f"{vintage}/manifest.json",
        "manifest_sha256": sha(manifest),
        "observed_at": max(s["observed_at"] for s in sources),
    }
    if not activate:
        return receipt
    temp = root / f".{vintage}.{os.getpid()}.tmp"
    persist(temp, encode(receipt))
    temp.replace(root / "accepted.json")
    return receipt


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("vintage", nargs="?", help="build and accept this local UTC edition offline")
    mode.add_argument("--download", action="store_true", help="download a new edition only")
    args = parser.parse_args(argv)
    if args.download:
        print(download(ROOT))
    else:
        print(build(args.vintage, ROOT))


if __name__ == "__main__":
    os.umask(0o077)
    main()
