"""NYC ACS Detailed Tables: separate five-year and one-year survey snapshots."""

import csv
import hashlib
import json
import re
import sqlite3
from collections import Counter
from collections.abc import Iterator
from contextlib import closing
from pathlib import Path

from backend.app.db.edition import reference_pointer
from backend.app.local_paths import DATA

ROOT = DATA / "ai/acs"
COUNTIES = ("36005", "36047", "36061", "36081", "36085")
CITY = "3651000"
TABLES = {
    "B01003": (1, "Total population"),
    "B01001": (49, "Total population"),
    "B19013": (1, "Households"),
    "B25001": (1, "Housing units"),
    "B25002": (3, "Housing units"),
    "B25003": (3, "Occupied housing units"),
    "B25024": (11, "Housing units"),
    "B25034": (11, "Housing units"),
    "B25040": (10, "Occupied housing units"),
    "B25064": (1, "Renter-occupied housing units paying cash rent"),
    "B25070": (11, "Renter-occupied housing units"),
}
MEDIANS = {"B19013": "USD 2024", "B25064": "USD 2024/month"}
SHELLS = "ACS20245YR_Table_Shells.txt"
GEOS = "Geos20245YR.txt"
ANNUAL_ROOT = ROOT.parent / "acs1"
ANNUAL_SHELLS = "ACS20251YR_Table_Shells.txt"
ANNUAL_GEOS = "Geos20251YR.txt"
ANNUAL_IDS = {f"0500000US{county}".encode() for county in COUNTIES} | {f"1600000US{CITY}".encode()}
ANNUAL_PERIOD = ["2025-01-01", "2025-12-31"]
ANNUAL_PUBLISHED = "2026-10-29"
COUNTY_PATTERN = "(?:" + "|".join(COUNTIES) + ")"
NYC = re.compile(
    rf"(?:0500000US{COUNTY_PATTERN}|1600000US{CITY}|1400000US{COUNTY_PATTERN}[0-9]{{6}})".encode()
)


def digest(path: Path) -> str:
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def filename(table: str) -> str:
    return f"acsdt5y2024-{table.lower()}.dat"


def definitions(path: Path) -> list[tuple]:
    """Parse the NYC project subset of the table shells; restore hierarchy."""
    result = []
    counts = Counter()
    path_labels = []
    with path.open(encoding="utf-8-sig") as stream:
        for row in csv.DictReader(stream, delimiter="|", quoting=csv.QUOTE_NONE):
            table = row["Table ID"]
            depth = int(row["Indent"])
            counts[table] += 1
            ordinal = counts[table]
            if (
                row["Universe"] != TABLES[table][1]
                or row["Type"] != "int"
                or row["Line"] != f"{ordinal}.0"
                or row["Unique ID"] != f"{table}_{ordinal:03}"
                or not row["Label"]
                or not row["Title"]
                or not 0 <= depth <= len(path_labels)
                or ((ordinal == 1) != (depth == 0))
            ):
                raise ValueError(f"Unexpected ACS variable metadata: {table} line {ordinal}")
            path_labels[depth:] = [row["Label"]]
            label = " / ".join(path_labels)
            unit = MEDIANS.get(table, "persons" if table.startswith("B01") else "housing units")
            if path.name == ANNUAL_SHELLS:
                unit = unit.replace("2024", "2025")
            result.append(
                (
                    row["Unique ID"],
                    label,
                    row["Universe"],
                    table,
                    row["Title"],
                    unit,
                    table not in MEDIANS,
                )
            )
    if counts != {k: n for k, (n, _) in TABLES.items()}:
        raise ValueError("Incomplete ACS metadata")
    return result


def geographies(path: Path) -> dict[str, tuple[str, str, str]]:
    """Only whole-geography summary levels 050 county, 140 tract and 160 NYC place."""
    result = {}
    with path.open(encoding="utf-8-sig") as stream:
        for row in csv.DictReader(stream, delimiter="|", quoting=csv.QUOTE_NONE):
            source_id = row["GEO_ID"]
            geoid = source_id[9:]
            level = {"050": "county", "140": "tract", "160": "place"}[row["SUMLEVEL"]]
            if (
                not NYC.fullmatch(source_id.encode())
                or not source_id.startswith(row["SUMLEVEL"])
                or row["STATE"] != "36"
                or row["COMPONENT"] != "00"
                or row["STATE"] + row["COUNTY"] + row["TRACT"] + row["PLACE"] != geoid
                or not row["NAME"]
                or geoid in result
            ):
                raise ValueError(f"Invalid or duplicate ACS geography {source_id}")
            result[geoid] = level, row["NAME"], source_id
    if path.name == ANNUAL_GEOS:
        if set(result) != {CITY, *COUNTIES}:
            raise ValueError("Expected only NYC place and five counties for ACS 2025 one-year")
        return result
    tracts = Counter(g[:5] for g in result if len(g) == 11)
    if not {CITY, *COUNTIES}.issubset(result) or tracts != dict(
        zip(COUNTIES, (361, 805, 310, 725, 126), strict=True)
    ):
        raise ValueError("Unexpected 2024 NYC ACS geography coverage")
    return result


# 2024 Detailed Table files encode annotations in the E/M pair, not separate EA/MA columns.
COMMON = {"": "null", "null": "null", "-999999999": "N", "-888888888": "(X)"}
ESTIMATE = {**COMMON, "-666666666": "-"}
MOE = {**COMMON, "-222222222": "**", "-333333333": "***", "-555555555": "*****"}
# Census 2024 NYC subset contains these two upper-open bins; do not treat as point medians.
OPEN = {("B19013", "250001"): "median+", ("B25064", "3501"): "median+"}


def number(raw: str, codes: dict[str, str]) -> tuple[int | None, str | None]:
    if raw in codes:
        return None, codes[raw]
    if not raw.isascii() or not raw.isdecimal():
        raise ValueError("Invalid ACS value or unknown sentinel")
    return int(raw), None


def pair(table: str, raw_e: str, raw_m: str) -> tuple:
    e, ea = number(raw_e, ESTIMATE)
    m, ma = number(raw_m, MOE)
    if ma == "***":
        if (table, raw_e) not in OPEN:
            raise ValueError("Unreviewed open-ended median encoding")
        e, ea = None, OPEN[table, raw_e]
    if ea and (m is not None or ma == "*****"):
        raise ValueError("ACS uncertainty without a usable estimate")
    return e, m, ea, ma, raw_e, raw_m


def records(path: Path, table: str, geos: dict) -> Iterator[tuple]:
    width = TABLES[table][0]
    columns = [f"{table}_{k}{n:03}" for n in range(1, width + 1) for k in "EM"]
    seen = set()
    with path.open(encoding="ascii") as stream:
        reader = csv.reader(stream, delimiter="|", quoting=csv.QUOTE_NONE)
        if next(reader, None) != ["GEO_ID", *columns]:
            raise ValueError(f"Wrong ACS table or E/M columns: {table}")
        for row in reader:
            if len(row) != len(columns) + 1:
                raise ValueError(f"Wrong ACS row width: {table}")
            geoid = row[0][9:]
            if geoid in seen or geoid not in geos or geos[geoid][2] != row[0]:
                raise ValueError(f"Duplicate or unknown ACS key: {table} {row[0]}")
            seen.add(geoid)
            values = []
            for n, (e, m) in enumerate(zip(row[1::2], row[2::2], strict=True), 1):
                entry = pair(table, e, m)
                values.append(entry[0])
                yield geoid, f"{table}_{n:03}", *entry
            if width > 1:
                # Check each parent against its direct children; B01001 is nested by sex.
                if None in values or (
                    (
                        values[0] != values[1] + values[25]
                        or values[1] != sum(values[2:25])
                        or values[25] != sum(values[26:])
                    )
                    if table == "B01001"
                    else values[0] != sum(values[1:])
                ):
                    raise ValueError(f"Invalid ACS composition: {table} {geoid}")
    if seen != set(geos):
        raise ValueError(f"Missing published ACS geographies: {table}")


SCHEMA = """
PRAGMA foreign_keys = ON;
CREATE TABLE geographies (
    geoid TEXT PRIMARY KEY, level TEXT NOT NULL, name TEXT NOT NULL, geo_id TEXT NOT NULL UNIQUE
) WITHOUT ROWID;
CREATE TABLE variables (
    variable TEXT PRIMARY KEY, label TEXT NOT NULL, universe TEXT NOT NULL,
    table_id TEXT NOT NULL, title TEXT NOT NULL, unit TEXT NOT NULL, additive INTEGER NOT NULL
) WITHOUT ROWID;
CREATE TABLE estimates (
    geoid TEXT REFERENCES geographies, variable TEXT REFERENCES variables,
    estimate INTEGER CHECK(estimate>=0), moe INTEGER CHECK(moe>=0),
    estimate_annotation TEXT, moe_annotation TEXT,
    raw_estimate TEXT NOT NULL, raw_moe TEXT NOT NULL,
    PRIMARY KEY (geoid, variable)
) WITHOUT ROWID;
"""


def validate(db: sqlite3.Connection, expected: int) -> dict:
    if (
        db.execute("PRAGMA integrity_check").fetchall() != [("ok",)]
        or db.execute("PRAGMA foreign_key_check").fetchall()
    ):
        raise ValueError("Invalid ACS database")
    # Shared populations must agree. Never pool the independent MOEs or sum published medians.
    for group in (
        ("B01003_001", "B01001_001"),
        ("B25001_001", "B25002_001", "B25024_001", "B25034_001"),
        ("B25002_002", "B25003_001", "B25040_001"),
        ("B25003_003", "B25070_001"),
    ):
        keys = ",".join("?" for _ in group)
        if db.execute(
            f"SELECT geoid FROM estimates WHERE variable IN ({keys}) "
            "GROUP BY geoid HAVING count(estimate) != ? OR min(estimate) != max(estimate)",
            (*group, len(group)),
        ).fetchone():
            raise ValueError(f"Conflicting ACS populations: {group}")
    n, e, m = db.execute("SELECT count(*),count(estimate),count(moe) FROM estimates").fetchone()
    if n != expected:
        raise ValueError("Incomplete ACS matrix")
    return {
        "cells": n,
        "usable_estimates": e,
        "numeric_moes": m,
        "annotations": db.execute(
            "SELECT estimate_annotation,moe_annotation,count(*) FROM estimates "
            "WHERE estimate_annotation IS NOT NULL OR moe_annotation IS NOT NULL "
            "GROUP BY 1,2 ORDER BY 1,2"
        ).fetchall(),
    }


# SHA-256 of sorted source/retained SHA-256 pairs (fixed 2024 data + shells + geographies).
# The explanatory HTML is not part of the release and has a separate receipt.
FINGERPRINT = "f89bc5ef2140ab071bf6bd4eac3b251f9db563360be8890953060308601aaa2a"


def build(root: Path, receipts: list[dict]) -> dict:
    raw = root / "raw"
    sources = sorted(receipts, key=lambda r: r["file"])
    identity = "".join(
        record[k]
        for record in sources
        if record["file"] != "annotations.html"
        for k in ("source_sha256", "sha256")
    )
    if hashlib.sha256(identity.encode()).hexdigest() != FINGERPRINT:
        raise ValueError("ACS release fingerprint changed; review before acceptance")
    if any(digest(raw / r["file"]) != r["sha256"] for r in sources):
        raise ValueError("Modified cached ACS artifact")
    variables = definitions(raw / SHELLS)
    geos = geographies(raw / GEOS)
    stage = root / "candidate.sqlite"
    stage.unlink(missing_ok=True)
    try:
        with closing(sqlite3.connect(stage)) as db, db:
            db.executescript(SCHEMA)
            db.executemany("INSERT INTO variables VALUES (?,?,?,?,?,?,?)", variables)
            db.executemany(
                "INSERT INTO geographies VALUES (?,?,?,?)", ((g, *v) for g, v in geos.items())
            )
            for table in TABLES:
                db.executemany(
                    "INSERT INTO estimates VALUES (?,?,?,?,?,?,?,?)",
                    records(raw / filename(table), table, geos),
                )
            checks = validate(db, len(geos) * len(variables))
        manifest = {
            "source": "U.S. Census Bureau ACS 2024 5-year Detailed Tables, Summary File",
            "period": ["2020-01-01", "2024-12-31"],
            "confidence": 0.90,
            "source_fingerprint": FINGERPRINT,
            "sqlite_sha256": digest(stage),
            "sqlite_bytes": stage.stat().st_size,
            "geographies": Counter(v[0] for v in geos.values()),
            "tracts_by_county": Counter(g[:5] for g in geos if len(g) == 11),
            "variables": len(variables),
            "tables": TABLES,
            "quality": checks,
            "transfer_bytes": sum(r["transfer_bytes"] for r in sources),
            "retained_bytes": sum(r["bytes"] for r in sources),
            "artifacts": sources,
        }
        pending = stage.with_suffix(".json")
        pending.write_text(json.dumps(manifest, indent=2, sort_keys=True) + "\n")
        stage.replace(root / "accepted.sqlite")
        pending.replace(root / "accepted.json")
        return manifest
    finally:
        stage.unlink(missing_ok=True)


def annual_directory(batch: str) -> Path:
    folder = ANNUAL_ROOT / "editions" / batch
    if not re.fullmatch("[0-9a-f]{64}", batch) or folder.resolve() != folder:
        raise ValueError("Invalid ACS edition identity")
    return folder


def annual_snapshot(pointer: dict | None = None) -> tuple[Path, dict]:
    """Resolve one immutable, checksum-verified edition, never the staging path."""
    if pointer is None:
        pointer = json.loads(reference_pointer(ANNUAL_ROOT / "accepted.json"))["current"]
    folder = annual_directory(pointer["batch"])
    receipt = folder / "manifest.json"
    path = folder / "estimates.sqlite"
    if receipt.is_symlink() or path.is_symlink() or digest(receipt) != pointer["manifest_sha256"]:
        raise ValueError("Invalid ACS 2025 receipt")
    record = json.loads(receipt.read_bytes())
    if (
        record["period"] != ANNUAL_PERIOD
        or record["published"] != ANNUAL_PUBLISHED
        or record["confidence"] != 0.90
        or record["geographies"] != {"place": 1, "county": 5}
        or record["quality"]["cells"] != len(ANNUAL_IDS) * sum(n for n, _ in TABLES.values())
        or record["quality"]["matched_estimate_moe_pairs"] != record["quality"]["cells"]
        or record["quality"]["B25032_controls"] != 3 * len(ANNUAL_IDS)
        or digest(path) != record["sqlite_sha256"]
    ):
        raise ValueError("Invalid ACS 2025 edition")
    return path, record


def research_status() -> dict:
    """Catalogue metadata, not estimates; survey, release and acquisition dates differ."""
    from backend.app.ai.acs_metrics import MEASURES

    _, record = annual_snapshot()
    return {
        "id": "acs1",
        "edition": record["source_fingerprint"],
        "first": record["period"][0],
        "last": record["period"][1],
        "complete_through": record["period"][1],
        "published": record["published"],
        "acquired": record["acquired"],
        "last_refresh": record["validated"],
        "count": record["quality"]["cells"],
        "metrics": list(MEASURES),
        "geographies": ["NYC place", "five NYC counties (boroughs)"],
        "missing": [],
        "notes": [
            "2025 ACS one-year survey estimates, 90% MOEs; not a 2026 population estimate.",
            "No tract estimates. Use ACS 2020–2024 five-year for tract/CDTA context.",
            "Census Detailed Tables. Statistical use only; do not identify households.",
        ],
    }
