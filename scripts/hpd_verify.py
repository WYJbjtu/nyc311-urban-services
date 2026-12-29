"""Independent read-only HPD field, geography and matched-window controls (no app queries)."""

import csv
import gzip
import hashlib
import json
import re
import sqlite3
from collections import Counter
from collections.abc import Iterator
from contextlib import closing
from datetime import date
from pathlib import Path

import openpyxl

from backend.app.local_paths import DATA

B, V = "kj4p-ruqc", "wvxf-dwi5"
FIELDS = {
    B: (
        "buildingid boroid bin block lot communityboard censustract lifecycle recordstatusid"
    ).split(),
    V: (
        "violationid buildingid boroid class inspectiondate approveddate novissueddate "
        "ordernumber novtype currentstatusid currentstatus currentstatusdate violationstatus "
        "communityboard bin bbl"
    ).split(),
}


def compare(
    db: sqlite3.Connection, directory: Path, feed: str, pages: list[dict]
) -> Iterator[tuple]:
    table = "buildings" if feed == B else "violations"
    fields = FIELDS[feed]
    sql = db.execute(
        f"SELECT {','.join(fields)},page,district,covered FROM {table} ORDER BY {fields[0]}"
    )
    last = 0
    for page, receipt in enumerate(pages):
        raw = directory / f"{feed}-{page:04}.csv.gz"
        clock = db.execute(
            "SELECT observed_at,sha256 FROM pages WHERE source=? AND page=?", (feed, page)
        ).fetchone()
        if clock != (receipt["observed_at"], receipt["sha256"]):
            raise ValueError("Page clock or checksum differs")
        n = 0
        with gzip.open(raw, "rt", newline="", encoding="utf-8-sig") as fp:
            for row in csv.DictReader(fp, strict=True):
                n += 1
                stored = sql.fetchone()
                if not stored or stored[-3] != page or int(row[fields[0]]) <= last:
                    raise ValueError("Page or identity mismatch")
                last = int(row[fields[0]])
                for name, value in zip(fields, stored[:-3], strict=True):
                    cell = row[name]
                    if cell and name.endswith("date"):
                        if not cell.endswith("T00:00:00.000"):
                            raise ValueError("Timestamp is not an HPD local date")
                        cell = date.fromisoformat(cell[:10]).isoformat()
                    if (str(value) if value is not None else "") != cell:
                        raise ValueError(
                            f"{table}: source to SQL mismatch in {name} on page {page}"
                        )
                yield row, stored[-2], stored[-1]
        if n != receipt["rows"]:
            raise ValueError("Truncated page")
    if sql.fetchone() is not None:
        raise ValueError("Unexpected extra rows")


def inspect(db: sqlite3.Connection, directory: Path, info: dict) -> dict:
    manifest = json.loads((directory / "manifest.json").read_bytes())
    with closing(
        openpyxl.load_workbook(directory / "violations.xlsx", read_only=True, data_only=True)
    ) as book:
        fields = {r[0]: r for r in book["Column Information"].values}
        if fields["NOVIssueDate"][1].strip() != "Date when the NOV was sent":
            raise ValueError("Check current HPD issuance semantics")
        codes = {str(r[0]): " ".join(r[2].split()) for r in list(book["Order Number"].values)[2:]}
        if codes != dict(db.execute("SELECT ordernumber,category FROM codes")):
            raise ValueError("HPD order mismatch")
    inventory = {}
    active = 0
    for row, district, covered in compare(db, directory, B, manifest[B]["pages"]):
        boro = int(row["boroid"])
        board = int(row["communityboard"] or "0")
        code = 100 * boro + board if 1 <= board <= (0, 12, 12, 18, 14, 3)[boro] else None
        eligible = row["recordstatusid"] == "1" and row["lifecycle"] == "Building"
        if (code, eligible) != (district, covered):
            raise ValueError("Bad building geography or eligibility")
        active += eligible
        inventory[row["buildingid"]] = (row["boroid"], code, eligible)
    periods: dict[str, Counter] = {"all": Counter()}
    through = info["complete_through"][5:]
    for row, district, covered in compare(db, directory, V, manifest[V]["pages"]):
        parent = inventory.get(row["buildingid"])
        expected = parent[1:] if parent and parent[0] == row["boroid"] else (None, False)
        if expected != (district, covered):
            raise ValueError("Wrong building join")
        day = row["novissueddate"][:10]
        if not "2025-01-01" <= day < info["end_exclusive"]:
            raise ValueError("Out of scope")
        order = row["ordernumber"]
        for key in ["all", day[:4]] if day[5:] <= through else ["all"]:
            counts = periods.setdefault(key, Counter())
            counts["issued"] += 1
            counts["covered"] += covered
            counts[row["class"]] += 1
            counts["filings_1507"] += order == "1507"
            counts["heat"] += order in ("664", "666", "964", "966")
            counts["hot_water"] += order in ("670", "970")
            counts["reissued"] += row["novtype"] == "Reissued"
            counts["status_after_issue_window"] += row["currentstatusdate"][:10] > info["last"]
    if len(inventory) != info["stats"]["buildings"] or active != info["stats"]["covered"]:
        raise ValueError("Inventory mismatch")
    if (
        periods["all"]["issued"] != info["stats"]["violations"]
        or periods["all"]["covered"] != info["stats"]["join"]["matched_violations"]
    ):
        raise ValueError("Issuance mismatch")
    return {
        "edition": directory.name,
        "inventory": len(inventory),
        "covered": active,
        "matched_through": through,
        "periods": periods,
    }


def main() -> None:
    root = DATA / "ai/hpd"
    pointer = json.loads((root / "research.json").read_bytes())
    if not re.fullmatch(r"\d{8}T\d{6}Z", pointer["active"]):
        raise ValueError("Requires a research HPD edition")
    directory = root / pointer["active"]
    raw = (directory / "accepted.json").read_bytes()
    if hashlib.sha256(raw).hexdigest() != pointer["sha256"]:
        raise ValueError("Unverified HPD receipt")
    path = (directory / "accepted.sqlite").as_uri() + "?mode=ro&immutable=1"
    with closing(sqlite3.connect(path, uri=True)) as db:
        print(json.dumps(inspect(db, directory, json.loads(raw)), indent=2))


if __name__ == "__main__":
    main()
