"""Refresh the 2025 one-year ACS Detailed Tables independently of the pinned ACS5.

The launcher serializes writers. Each Census file has a resumable receipt; publication
is a single local pointer rename, only after full matrix and independent checks.
"""

import argparse
import csv
import hashlib
import json
import os
import sqlite3
from contextlib import closing
from datetime import UTC, datetime
from pathlib import Path

import httpx

from backend.app.ai import acs_store as store
from scripts import acs

BASE = "https://www2.census.gov/programs-surveys/acs/summary_file/2025/table-based-SF/"
CONTROL = "B25032"  # Independent occupied / owner / renter counts in Tenure by Units in Structure


def filename(table: str) -> str:
    return f"acsdt1y2025-{table.lower()}.dat"


SOURCES = {
    store.ANNUAL_SHELLS: BASE + "documentation/" + store.ANNUAL_SHELLS,
    store.ANNUAL_GEOS: BASE + "documentation/" + store.ANNUAL_GEOS,
    **{filename(k): BASE + "data/1YRData/" + filename(k) for k in [*store.TABLES, CONTROL]},
}


def pointer() -> dict:
    path = store.ANNUAL_ROOT / "accepted.json"
    return json.loads(path.read_bytes()) if path.exists() else {"current": None}


def probe(client: httpx.Client) -> dict:
    # Census supplies modification times but no ETags. Refuse to guess unchanged
    # when validators are missing, and check both the HEAD and the received byte count.
    listing = client.get(BASE + "data/")
    listing.raise_for_status()
    if 'href="1YRData/"' not in listing.text:
        raise ValueError("Cannot verify Census publication directory")
    files = {}
    for name, url in SOURCES.items():
        response = client.head(url)
        response.raise_for_status()
        files[name] = [response.headers["last-modified"], int(response.headers["content-length"])]
    batch = hashlib.sha256(json.dumps(files, sort_keys=True).encode()).hexdigest()
    current = pointer()["current"]
    return {
        "batch": batch,
        "changed": not current or current["batch"] != batch,
        "2021-2025_five_year_directory_available": 'href="5YRData/"' in listing.text,
        "files": files,
    }


def identity(receipts: list[dict]) -> str:
    ordered = sorted(receipts, key=lambda row: row["file"])
    return hashlib.sha256(
        "".join(r[k] for r in ordered for k in ("source_sha256", "sha256")).encode()
    ).hexdigest()


def independent(db: sqlite3.Connection, raw: Path) -> dict:
    """Read by published column names, not the ordinal-pair ingestion parser."""
    matrix = {
        (g, var): (est, moe, ann)
        for g, var, est, moe, ann in db.execute(
            "SELECT geo_id, variable, estimate, moe, moe_annotation "
            "FROM estimates JOIN geographies USING (geoid)"
        )
    }
    remaining = matrix.copy()
    for table, (width, _) in store.TABLES.items():
        with (raw / filename(table)).open(encoding="ascii") as file:
            for row in csv.DictReader(file, delimiter="|"):
                for line in range(1, width + 1):
                    key = row["GEO_ID"], f"{table}_{line:03}"
                    estimate = int(row[f"{table}_E{line:03}"])
                    moe = int(row[f"{table}_M{line:03}"])
                    expected = (
                        (estimate, None, "*****") if moe == -555555555 else (estimate, moe, None)
                    )
                    if remaining.pop(key, None) != expected:
                        raise ValueError(
                            f"ACS matrix differs from published estimate or MOE: {key}"
                        )
    if remaining:
        raise ValueError("Unmatched estimates in ACS matrix")
    ids = set(store.ANNUAL_IDS)
    with (raw / filename(CONTROL)).open(encoding="ascii") as file:
        for row in csv.DictReader(file, delimiter="|"):
            geo = row["GEO_ID"]
            ids.remove(geo.encode())
            for n, line in enumerate([1, 2, 13], 1):
                pair = int(row[f"B25032_E{line:03}"]), int(row[f"B25032_M{line:03}"])
                if matrix[geo, f"B25003_{n:03}"][:2] != pair:
                    raise ValueError("Tenure estimates or MOEs disagree with independent B25032")
    if ids:
        raise ValueError("Missing geographies in B25032")
    return {"matched_estimate_moe_pairs": len(matrix), "B25032_controls": len(store.ANNUAL_IDS) * 3}


def build(folder: Path, receipts: list[dict]) -> dict:
    raw = folder / "raw"
    geos = store.geographies(raw / store.ANNUAL_GEOS)
    variables = store.definitions(raw / store.ANNUAL_SHELLS)
    # Metric line mappings are reusable only when the hierarchy, labels, universes
    # and units are unchanged apart from dollar vintage. Never merge survey periods.
    expected = store.definitions(store.ROOT / "raw" / store.SHELLS)
    if sorted(variables) != sorted(
        tuple(v.replace("2024", "2025") if isinstance(v, str) else v for v in row)
        for row in expected
    ):
        raise ValueError("ACS table definitions changed; review metric mappings")
    stage = folder / "candidate.sqlite"
    stage.unlink(missing_ok=True)
    with closing(sqlite3.connect(stage)) as db, db:
        db.executescript(store.SCHEMA)
        db.executemany("INSERT INTO variables VALUES (?,?,?,?,?,?,?)", variables)
        db.executemany(
            "INSERT INTO geographies VALUES (?,?,?,?)", ((g, *v) for g, v in geos.items())
        )
        for table in store.TABLES:
            db.executemany(
                "INSERT INTO estimates VALUES (?,?,?,?,?,?,?,?)",
                store.records(raw / filename(table), table, geos),
            )
        checks = store.validate(db, len(geos) * len(variables))
        checks.update(independent(db, raw))
    record = {
        "source": "U.S. Census Bureau ACS 2025 1-year Detailed Tables, Summary File",
        "period": store.ANNUAL_PERIOD,
        "published": store.ANNUAL_PUBLISHED,
        "acquired": max(r["retrieved"] for r in receipts),
        "validated": datetime.now(UTC).isoformat(),
        "source_fingerprint": identity(receipts),
        "confidence": 0.90,
        "geographies": {"county": len(store.COUNTIES), "place": 1},
        "tables": store.TABLES,
        "variables": len(variables),
        "quality": checks,
        "sqlite_sha256": store.digest(stage),
        "sqlite_bytes": stage.stat().st_size,
        "transfer_bytes": sum(r["transfer_bytes"] for r in receipts),
        "retained_bytes": sum(r["bytes"] for r in receipts),
        "artifacts": receipts,
    }
    stage.replace(folder / "estimates.sqlite")
    temporary = folder / "manifest.pending"
    temporary.write_text(json.dumps(record, indent=2, sort_keys=True) + "\n")
    temporary.replace(folder / "manifest.json")
    return record


def verify(candidate: dict | None = None) -> dict:
    path, record = store.annual_snapshot(candidate)
    raw = path.parent / "raw"
    receipts = record["artifacts"]
    if (
        {r["file"]: r["url"] for r in receipts} != SOURCES
        or len(receipts) != len(SOURCES)
        or identity(receipts) != record["source_fingerprint"]
        or any(
            store.digest(raw / r["file"]) != r["sha256"]
            or json.loads((raw / (r["file"] + ".json")).read_bytes()) != r
            for r in receipts
        )
    ):
        raise ValueError("ACS 2025 artifact mismatch")
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as db:
        checks = store.validate(
            db, len(store.ANNUAL_IDS) * sum(n for n, _ in store.TABLES.values())
        )
        checks.update(independent(db, raw))
        if json.loads(json.dumps(checks)) != record["quality"]:
            raise ValueError("ACS quality receipt mismatch")
    return checks


def verify_legacy() -> dict:
    """Verify the independently pinned 2024 edition without rewriting any receipts."""
    manifest = json.loads((store.ROOT / "accepted.json").read_bytes())
    sources = [r for r in manifest["artifacts"] if r["file"] != "annotations.html"]
    if (
        identity(sources) != store.FINGERPRINT
        or manifest["source_fingerprint"] != store.FINGERPRINT
        or manifest["period"] != ["2020-01-01", "2024-12-31"]
        or any(store.digest(store.ROOT / "raw" / r["file"]) != r["sha256"] for r in sources)
    ):
        raise ValueError("Preserved ACS5 edition is not intact")
    checks = acs.verify(offline=True, persist=False)
    if checks != json.loads((store.ROOT / "verified.json").read_bytes()):
        raise ValueError("Preserved ACS5 VRE receipt mismatch")
    return {"edition": store.FINGERPRINT, "VRE_matches": checks["matched_estimates_and_moes"]}


def activate(candidate: dict) -> None:
    verify(candidate)
    current = pointer()["current"]
    if current != candidate:
        pending = store.ANNUAL_ROOT / "pending.json"
        pending.write_text(json.dumps({"current": candidate, "previous": current}, indent=2) + "\n")
        pending.replace(store.ANNUAL_ROOT / "accepted.json")


def refresh(client: httpx.Client, info: dict) -> None:
    if not info["changed"]:
        verify()
        return
    folder = store.annual_directory(info["batch"])
    raw = folder / "raw"
    if raw.is_symlink():
        raise ValueError("Invalid ACS artifact directory")
    raw.mkdir(parents=True, exist_ok=True)
    manifest = folder / "manifest.json"
    if not manifest.exists():
        receipts = []
        for name, url in SOURCES.items():
            receipt = acs.artifact(client, name, offline=False, raw=raw, url=url)
            if [receipt["last_modified"], receipt["source_bytes"]] != info["files"][name]:
                raise ValueError("Census source changed during acquisition; retry refresh")
            receipts.append(receipt)
        if probe(client)["batch"] != info["batch"]:
            raise ValueError("Census source changed during acquisition; retry refresh")
        build(folder, receipts)
    activate({"batch": info["batch"], "manifest_sha256": store.digest(manifest)})


def run(action: str) -> dict:
    if action in {"check", "refresh"}:
        with httpx.Client(timeout=45, headers={"Accept-Encoding": "identity"}) as client:
            info = probe(client)
            if action == "check":
                return {k: v for k, v in info.items() if k != "files"}
            verify_legacy()
            refresh(client, info)
    elif action == "rollback":
        previous = pointer().get("previous")
        if not previous:
            raise ValueError("No earlier annual ACS edition. ACS5 remains separately available.")
        activate(previous)
    elif action == "verify":
        verify()
        return {**store.research_status(), "preserved_acs5": verify_legacy()}
    else:
        raise ValueError("Unknown ACS action")
    return store.research_status()


if __name__ == "__main__":
    os.umask(0o077)
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("check", "refresh", "verify", "rollback"))
    print(json.dumps(run(parser.parse_args().action), indent=2))
