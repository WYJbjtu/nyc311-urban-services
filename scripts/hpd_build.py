"""Build a new immutable research read model, without contacting any database service."""

import csv
import gzip
import json
import sqlite3
from collections.abc import Iterator
from contextlib import closing
from datetime import date
from pathlib import Path

import openpyxl

from backend.app.schemas.geography import DISTRICTS
from scripts.hpd import FIELDS, LEGACY_END, B, V, cohort, save, sha, verify

# A changed workbook (including its condition examples) requires human review.
REVIEWED = {
    V: "d7c1ecbb0507ef4e0b0e316931155fe9861ed51bed88904731405bffc171f093",
    B: "26dbaa8df550bd254e7e7cda6446bbce2593c672c8436cfcab5f37188b3cc58b",
}
SCHEMA = """
CREATE TABLE pages(source TEXT, page INTEGER, observed_at TEXT NOT NULL, sha256 TEXT NOT NULL,
                   PRIMARY KEY(source,page)) STRICT;
CREATE TABLE codes(ordernumber TEXT PRIMARY KEY, description TEXT NOT NULL, category TEXT NOT NULL,
                   short TEXT NOT NULL) STRICT;
CREATE TABLE buildings(
 buildingid INTEGER PRIMARY KEY, boroid INTEGER NOT NULL CHECK(boroid BETWEEN 1 AND 5),
 bin INTEGER, block INTEGER, lot INTEGER, communityboard INTEGER, censustract TEXT,
 lifecycle TEXT, recordstatusid INTEGER, page INTEGER NOT NULL, district INTEGER,
 covered INTEGER NOT NULL CHECK(covered IN(0,1))) STRICT;
CREATE TABLE violations(
 violationid INTEGER PRIMARY KEY, buildingid INTEGER, boroid INTEGER NOT NULL
 CHECK(boroid BETWEEN 1 AND 5), class TEXT CHECK(class IN('A','B','C','I')),
 inspectiondate TEXT, approveddate TEXT, novissueddate TEXT NOT NULL
 CHECK(novissueddate >= '2025-01-01' AND novissueddate < '2027-01-01'), ordernumber TEXT,
 novtype TEXT CHECK(novtype IN('Original','Reissued')), currentstatusid INTEGER,
 currentstatus TEXT, currentstatusdate TEXT, violationstatus TEXT
 CHECK(violationstatus IN('Open','Close')), communityboard TEXT, bin TEXT, bbl TEXT,
 page INTEGER NOT NULL, district INTEGER, covered INTEGER NOT NULL CHECK(covered IN(0,1))) STRICT;
"""
INDEXES = """
CREATE INDEX building_area ON buildings(covered,boroid,district);
CREATE INDEX violation_board ON violations(district,novissueddate);
CREATE INDEX violation_area ON violations(boroid,novissueddate);
CREATE INDEX violation_code ON violations(ordernumber,novissueddate);
CREATE INDEX violation_day ON violations(novissueddate);
ANALYZE;
"""


def codes(path: Path) -> Iterator[tuple[str, ...]]:
    with closing(openpyxl.load_workbook(path, read_only=True, data_only=True)) as book:
        rows = book["Order Number"].values
        next(rows)
        if next(rows)[:4] != ("Order Number", "Full Description", "Category", "Short Description"):
            raise ValueError("Unexpected dictionary columns")
        for row in rows:
            if not all(row[:4]):
                raise ValueError("Incomplete order definition")
            yield tuple(" ".join(str(v).split()) for v in row[:4])


def district(boro: int, board: str | None) -> int | None:
    if not board or not board.isdecimal() or not 1 <= int(board) <= 18:
        return None
    key = boro * 100 + int(board)
    return key if key in DISTRICTS else None


def calendar(raw: str | None) -> str | None:
    if not raw:
        return None
    if raw[10:] != "T00:00:00.000":
        raise ValueError("New time precision: review before projecting calendar day")
    return date.fromisoformat(raw[:10]).isoformat()


def load(db: sqlite3.Connection, folder: Path, state: dict) -> None:
    db.executescript(SCHEMA)
    db.executemany("INSERT INTO codes VALUES(?,?,?,?)", codes(folder / "violations.xlsx"))
    # Both maps and tables key only on HPD IDs. Missing links remain in the issuance cohort.
    areas: dict[int, tuple[int, int | None, int]] = {}
    for src, table in [(B, "buildings"), (V, "violations")]:
        sql = (
            f"INSERT INTO {table} VALUES("
            + ",".join("?" for _ in range(len(FIELDS[src]) + 3))
            + ")"
        )
        for i, p in enumerate(state[src]["pages"]):
            db.execute("INSERT INTO pages VALUES(?,?,?,?)", (src, i, p["observed_at"], p["sha256"]))
            rows = []
            with gzip.open(
                folder / f"{src}-{i:04}.csv.gz", "rt", encoding="utf-8-sig", newline=""
            ) as fp:
                reader = csv.reader(fp, strict=True)
                if next(reader) != FIELDS[src]:
                    raise ValueError("Wrong columns")
                for raw in reader:
                    row = [s if s.strip() else None for s in raw]
                    if not row[0]:
                        raise ValueError("Missing identity")
                    if src == B:
                        boro = int(raw[1])
                        code = district(boro, row[5])
                        active = int(row[7] == "Building" and row[8] == "1")
                        areas[int(raw[0])] = (boro, code, active)
                    else:
                        for j in (4, 5, 6, 11):
                            row[j] = calendar(row[j])
                        match = areas.get(int(raw[1])) if row[1] else None
                        code, active = (
                            (match[1], match[2]) if match and match[0] == int(raw[2]) else (None, 0)
                        )
                    rows.append((*row, i, code, active))
            db.executemany(sql, rows)
            if len(rows) != p["rows"]:
                raise ValueError("Page changed")
        db.commit()
    db.executescript(INDEXES)


def audit(db: sqlite3.Connection, state: dict) -> dict:
    db.row_factory = sqlite3.Row
    counts = {}
    for src, table in [(B, "buildings"), (V, "violations")]:
        key = FIELDS[src][0]
        r = db.execute(
            f"SELECT count(*),count(distinct {key}),count(distinct boroid) FROM {table}"
        ).fetchone()
        n = state[src]["after"]["count"]
        if tuple(r) != (n, n, 5):
            raise ValueError("Identity, coverage or count failure")
        counts[table] = n
    join = dict(
        db.execute("""SELECT count(*) AS rows, count(distinct v.buildingid) AS distinct_buildings,
      sum(b.buildingid IS NULL) AS unmatched, sum(v.boroid<>b.boroid) AS conflict,
      sum(v.district IS NULL) AS no_district, sum(v.covered) AS matched_violations,
      count(distinct v.buildingid) FILTER(WHERE v.covered) AS matched_buildings,
      sum(v.currentstatusdate>(SELECT max(novissueddate) FROM violations)) AS late_status,
      sum(c.ordernumber IS NULL) AS unmapped,
      sum(v.district IS NOT (CASE WHEN b.boroid=v.boroid THEN b.district END)
        OR v.covered<>coalesce(b.covered AND b.boroid=v.boroid,0)) AS bad_alignment
      FROM violations v LEFT JOIN buildings b USING(buildingid) LEFT JOIN codes c USING(ordernumber)
    """).fetchone()
    )
    if join["rows"] != counts["violations"] or join["bad_alignment"]:
        raise ValueError("Building join or order key multiplied or misaligned")
    if db.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
        raise ValueError("Integrity failure")
    counts["join"] = join
    counts["covered"] = db.execute("SELECT sum(covered) FROM buildings").fetchone()[0]
    counts["missing"] = {}
    for src, table in [(B, "buildings"), (V, "violations")]:
        checks = ",".join(f"sum({k} IS NULL) AS {k}" for k in FIELDS[src])
        counts["missing"][table] = dict(db.execute(f"SELECT {checks} FROM {table}").fetchone())
    return counts


def build(folder: Path, *, end: str = LEGACY_END, versioned: bool = False) -> dict:
    if not versioned and end != LEGACY_END:
        raise ValueError("The expanded cohort requires a separate versioned store")
    manifest = folder / "manifest.json"
    digest = sha(manifest)
    state = json.loads(manifest.read_bytes())
    for source in (B, V):
        entry = state[source]
        if (
            "after" not in entry
            or "revision_conflict" in entry
            or entry["dictionary_sha256"] != REVIEWED[source]
        ):
            raise ValueError("Incomplete or unreviewed edition")
        verify(folder, source, entry, end)
    target = (folder if versioned else folder.parent) / "accepted.sqlite"
    report = target.with_suffix(".json")
    temp = folder / "build.sqlite"
    temp.unlink(missing_ok=True)
    with closing(sqlite3.connect(temp)) as db:
        db.execute("PRAGMA temp_store=MEMORY")
        load(db, folder, state)
        stats = audit(db, state)
    if sha(manifest) != digest:
        raise ValueError("Changed manifest")
    for source in (B, V):
        verify(folder, source, state[source], end)
    info = {
        "schema": 1,
        "edition": folder.name,
        "where": cohort(end),
        "observed_at": state[V]["pages"][-1]["observed_at"],
        "inventory_observed_at": state[B]["pages"][-1]["observed_at"],
        "sqlite_sha256": sha(temp),
        "manifest_sha256": digest,
        "stats": stats,
    }
    temp.replace(target)
    save(report, info)
    if not versioned:
        print(json.dumps(info, indent=2))
    return info
