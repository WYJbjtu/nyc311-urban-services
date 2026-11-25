"""Durably charge every record-page attempt to the single 2025 scale campaign."""

import argparse
import os
import sqlite3
from contextlib import closing
from pathlib import Path

LIMIT = 3_500_000
LEDGER = Path(__file__).resolve().parents[1] / ".local/scale-2025/acquisition.sqlite3"


def initialize(path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    # Never zero an existing ledger, including after an interrupted initialization.
    os.close(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600))
    with closing(sqlite3.connect(path)) as db, db:
        db.execute("PRAGMA synchronous=FULL")
        db.execute(
            "CREATE TABLE budget (id INTEGER PRIMARY KEY CHECK(id=1), ceiling INTEGER NOT NULL, "
            "reserved INTEGER NOT NULL CHECK(reserved BETWEEN 0 AND ceiling), "
            "attempts INTEGER NOT NULL)"
        )
        db.execute("INSERT INTO budget VALUES(1,?,0,0)", (LIMIT,))


def balance(path: Path = LEDGER) -> tuple[int, int]:
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as db:
        ceiling, used, attempts = db.execute(
            "SELECT ceiling,reserved,attempts FROM budget WHERE id=1"
        ).fetchone()
        if ceiling != LIMIT or not 0 <= attempts <= used <= LIMIT:
            raise ValueError("inconsistent budget")
        return used, attempts


def reserve(rows: int, path: Path = LEDGER, *, scope: tuple[int, str] | None = None) -> None:
    if path == LEDGER and scope is None and (path.parent / "campaign-v1.json").exists():
        raise ValueError("record acquisition restricted to the bound campaign")
    if type(rows) is not int or not 1 <= rows <= LIMIT:
        raise ValueError("invalid record-page budget")
    # mode=rw: a missing file after a crash must stop the stage, not start a new allowance.
    with closing(sqlite3.connect(path.as_uri() + "?mode=rw", uri=True, timeout=5)) as db, db:
        db.execute("PRAGMA synchronous=FULL")
        result = db.execute(
            "UPDATE budget SET reserved=reserved+?, attempts=attempts+1 "
            "WHERE id=1 AND ceiling=? AND reserved+?<=ceiling",
            (rows, LIMIT, rows),
        )
        if result.rowcount != 1:
            raise ValueError("cumulative acquisition budget exhausted or inconsistent")
        if scope is not None:
            db.execute(
                "CREATE TABLE IF NOT EXISTS page_attempt (attempt INTEGER PRIMARY KEY, "
                "month INTEGER NOT NULL, query_sha256 TEXT NOT NULL, rows INTEGER NOT NULL)"
            )
            db.execute(
                "INSERT INTO page_attempt SELECT attempts,?,?,? FROM budget WHERE id=1",
                (*scope, rows),
            )
    # Commit precedes the network request. Even timeout, lost response or crash is charged.


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--init",
        action="store_true",
        required=True,
        help="One-time only; never recreate a lost ledger to resume.",
    )
    parser.parse_args()
    initialize(LEDGER)


if __name__ == "__main__":
    main()
