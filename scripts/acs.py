"""Acquire and verify a pinned NYC subset of the Census Bureau 2024 five-year Summary Files."""

import argparse
import csv
import hashlib
import io
import json
import os
import sqlite3
import time
import zipfile
from contextlib import closing
from datetime import UTC, datetime
from pathlib import Path

import httpx

from backend.app.ai import acs_store as store

BASE = "https://www2.census.gov/programs-surveys/acs/summary_file/2024/table-based-SF/"
NOTES = (
    "https://www.census.gov/data/developers/data-sets/acs-1year/"
    "notes-on-acs-estimate-and-annotation-values.html"
)
TABLE_KEYS = {key.encode() for key in store.TABLES}
SOURCES = {
    "annotations.html": NOTES,
    store.SHELLS: BASE + "documentation/" + store.SHELLS,
    store.GEOS: BASE + "documentation/" + store.GEOS,
    **{
        store.filename(table): BASE + "data/5YRData/" + store.filename(table)
        for table in store.TABLES
    },
}
RAW = store.ROOT / "raw"
VRE = "https://www2.census.gov/programs-surveys/acs/replicate_estimates/2024/data/5-year/"
CONTROLS = {
    f"{table}{suffix}.csv": f"{VRE}{level}/{table}{suffix}.csv.zip"
    for table in ("B01003", "B25002")
    for level, suffix in (("050", ""), ("140", "_36"))
}


def retain(name: str, line: bytes) -> bool:
    if name == "annotations.html":
        return True
    if name in {store.SHELLS, store.ANNUAL_SHELLS}:
        return line.partition(b"|")[0] in TABLE_KEYS
    key = (
        line.split(b"|", 41)[40]
        if name in {store.GEOS, store.ANNUAL_GEOS}
        else line.partition(b"|")[0]
    )
    if name == store.ANNUAL_GEOS or name.startswith("acsdt1y2025-"):
        return key in store.ANNUAL_IDS
    return store.NYC.fullmatch(key) is not None


def subset(response: httpx.Response, path: Path, name: str) -> dict:
    """Discard other geographies as bytes arrive; keep selected lines verbatim."""
    digest = hashlib.sha256()
    pending = b""
    size = rows = kept = 0
    with path.open("wb") as target:
        for chunk in response.iter_bytes(65536):
            digest.update(chunk)
            size += len(chunk)
            parts = (pending + chunk).split(b"\n")
            pending = parts.pop()
            for line in parts:
                if not rows or retain(name, line):
                    target.write(line + b"\n")
                    kept += 1
                rows += 1
        if pending:
            if retain(name, pending):
                target.write(pending)
                kept += 1
            rows += 1
    if kept < 2:
        raise ValueError(f"No matching ACS rows: {name}")
    return {
        "transfer_bytes": response.num_bytes_downloaded,
        "encoding": response.headers.get("content-encoding", "identity"),
        "source_bytes": size,
        "source_sha256": digest.hexdigest(),
        "source_lines": rows,
        "retained_lines": kept,
        "last_modified": response.headers.get("last-modified"),
        "retrieved": datetime.now(UTC).isoformat(),
        "bytes": path.stat().st_size,
        "sha256": store.digest(path),
    }


def control_subset(response: httpx.Response, path: Path, name: str) -> dict:
    """Separate official VRE product. Keep only NYC county / tract lines; never extract a ZIP."""
    data = response.read()
    level = "140" if name.endswith("_36.csv") else "050"
    member = f"{level}/{name}"
    rows = kept = 0
    with zipfile.ZipFile(io.BytesIO(data)) as archive, path.open("wb") as target:
        with archive.open(member) as csv_file:
            for line in csv_file:
                if not rows or store.NYC.fullmatch(line.split(b",", 2)[1]):
                    target.write(line)
                    kept += 1
                rows += 1
    if kept < 2:
        raise ValueError(f"Missing ACS verification sample: {name}")
    return {
        "transfer_bytes": response.num_bytes_downloaded,
        "source_bytes": len(data),
        "source_sha256": hashlib.sha256(data).hexdigest(),
        "source_lines": rows,
        "retained_lines": kept,
        "last_modified": response.headers.get("last-modified"),
        "retrieved": datetime.now(UTC).isoformat(),
        "bytes": path.stat().st_size,
        "sha256": store.digest(path),
    }


def artifact(
    client: httpx.Client,
    name: str,
    offline: bool,
    *,
    raw: Path | None = None,
    url: str | None = None,
) -> dict:
    raw = raw or RAW
    path = raw / name
    receipt = raw / (name + ".json")
    url = url or (CONTROLS[name] if name in CONTROLS else SOURCES[name])
    if receipt.exists():
        record = json.loads(receipt.read_text())
        if (
            record["file"] != name
            or record["url"] != url
            or record["sha256"] != store.digest(path)
            or record["bytes"] != path.stat().st_size
        ):
            raise ValueError(f"Source or checksum mismatch: {name}")
        return record
    if offline:
        raise FileNotFoundError(receipt)
    temp = raw / (name + ".part")
    for attempt in range(1, 4):
        try:
            with client.stream("GET", url) as response:
                response.raise_for_status()
                if response.status_code != 200:
                    raise ValueError("Not a complete HTTP response")
                extract = control_subset if name in CONTROLS else subset
                record = extract(response, temp, name)
            record.update(file=name, url=url, attempts=attempt)
            temp.replace(path)
            temp.write_text(json.dumps(record, indent=2, sort_keys=True) + "\n")
            temp.replace(receipt)
            print(
                name,
                record["transfer_bytes"],
                "B received; retained",
                record["retained_lines"],
                "lines",
                flush=True,
            )
            return record
        except httpx.HTTPError:
            if attempt == 3:
                raise
            time.sleep(2**attempt)
        finally:
            temp.unlink(missing_ok=True)
    raise AssertionError


def acquire(offline: bool) -> list[dict]:
    RAW.mkdir(parents=True, exist_ok=True)
    receipts = []
    with httpx.Client(timeout=60, headers={"Accept-Encoding": "gzip"}) as client:
        for name in SOURCES:
            receipts.append(artifact(client, name, offline))
            if name == store.SHELLS:
                print("Verified definitions:", len(store.definitions(RAW / name)), flush=True)
            if name == store.GEOS:
                print("Verified geographies:", len(store.geographies(RAW / name)), flush=True)
    return receipts


def verify(offline: bool, *, persist: bool = True) -> dict:
    """Compare the independently published long VRE records with the accepted matrix."""
    path = store.ROOT / "accepted.sqlite"
    digest = store.digest(path)
    if digest != json.loads(path.with_suffix(".json").read_text())["sqlite_sha256"]:
        raise ValueError("Invalid accepted database")
    with httpx.Client(timeout=60) as client:
        receipts = [artifact(client, name, offline) for name in CONTROLS]
    remaining = {}
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as db:
        for geo, variable, e, m, ma in db.execute(
            "SELECT geo_id,variable,estimate,moe,moe_annotation "
            "FROM estimates JOIN geographies USING (geoid) JOIN variables USING (variable) "
            "WHERE table_id IN ('B01003','B25002') AND level IN ('county','tract')"
        ):
            remaining[geo, variable] = e, 0 if ma == "*****" else m, ma == "*****"
    expected = len(remaining)
    for name in CONTROLS:
        with (RAW / name).open(encoding="utf-8-sig", newline="") as stream:
            for row in csv.DictReader(stream):
                key = row["GEOID"], f"{row['TBLID']}_{int(row['ORDER']):03}"
                published = int(row["ESTIMATE"]), int(row["MOE"]), row["CME"] == "*****"
                if remaining.pop(key, None) != published:
                    raise ValueError(f"Mismatched / duplicate ACS verification record {key}")
    if remaining or expected != 4 * (2327 + 5) or store.digest(path) != digest:
        raise ValueError("Incomplete ACS verification")
    checks = {
        "sqlite_sha256": digest,
        "matched_estimates_and_moes": expected,
        "transfer_bytes": sum(r["transfer_bytes"] for r in receipts),
        "retained_bytes": sum(r["bytes"] for r in receipts),
        "artifacts": receipts,
    }
    if persist:
        (store.ROOT / "verified.json").write_text(
            json.dumps(checks, sort_keys=True, indent=2) + "\n"
        )
    return checks


def main() -> None:
    os.umask(0o077)
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--download", action="store_true", help="Fetch missing official files")
    parser.add_argument("--verify", action="store_true", help="Read-only check against Census VRE")
    args = parser.parse_args()
    manifest = (
        verify(not args.download)
        if args.verify
        else store.build(store.ROOT, acquire(not args.download))
    )
    print(json.dumps({k: v for k, v in manifest.items() if k != "artifacts"}, indent=2))


if __name__ == "__main__":
    main()
