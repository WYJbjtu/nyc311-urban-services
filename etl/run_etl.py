"""Accept a verified capture one bounded page transaction at a time."""

import argparse
from collections import defaultdict
from collections.abc import Callable
from datetime import datetime
from pathlib import Path

from sqlalchemy import Connection

from etl.config import batch, target
from etl.fetch_nyc311 import MAX_ROWS, SOURCE, VERSION, canonical, digest, records
from etl.load_raw import land
from etl.mapping import DATES, TEXT, Invalid, mapped
from etl.month_scope import Month

SQL = Path(__file__).with_name("sql")
PAYLOAD = (*TEXT.values(), *DATES.values(), "lon", "lat")
STAGED = ("external_request_id", *PAYLOAD, "source_row_updated_at", "source_observed_at")
STORED = """SELECT r.*, c.category_label,
 ST_X(position::geometry) AS lon, ST_Y(position::geometry) AS lat
 FROM service_requests r JOIN data_sources s USING(source_id)
 LEFT JOIN categories c USING(category_id)
 WHERE s.source_key=%(source_key)s AND external_request_id=ANY(%(keys)s::text[])"""


def classify(row: dict, observed: datetime, old: dict | None) -> tuple[str, str]:
    if old is None:
        return "insert", "new_key"
    prior = old["source_observed_at"]
    before = old["source_row_updated_at"]
    now = row["source_row_updated_at"]
    same = all(row[k] == old[k] for k in PAYLOAD)
    if observed < prior:
        return "stale", "contradictory_clock" if now and before and now > before else "older_fetch"
    if old["mapping_version"] != VERSION:
        return "hold", "mapping_change"
    if observed == prior:
        return ("replay", "identical") if same and before == now else ("conflict", "equal_time")
    if before is not None and (now is None or now < before or (now == before and not same)):
        return "hold", "portal_clock"
    return "update", "newer_fetch"


def accept_page(c: Connection, m: dict, i: int, root: Path, month: Month | None = None) -> None:
    p = m["pages"][i]
    args = {"capture": m["capture"], "page": i, "source_key": SOURCE, "mapping_version": VERSION}
    # Match the immutable raw landing to the verified manifest before any acceptance.
    part = (
        c.exec_driver_sql(
            "SELECT * FROM etl_v2.parts WHERE capture=%(capture)s AND page=%(page)s FOR UPDATE",
            args,
        )
        .mappings()
        .one()
    )
    if part["manifest_hash"] != digest(canonical(m)):
        raise ValueError("wrong raw landing")
    if part["accepted"]:
        return
    rows = (
        c.exec_driver_sql(
            "SELECT payload FROM etl_v2.raw_rows WHERE capture=%(capture)s "
            "AND page=%(page)s ORDER BY line",
            args,
        )
        .scalars()
        .all()
    )
    data = (root / p["file"]).read_bytes()
    if digest(data) != p["sha256"] or rows != records(data):
        raise ValueError("raw contents differ")
    # Also excludes non-cooperating ordinary INSERT/UPDATE writers until commit.
    c.exec_driver_sql("SET LOCAL lock_timeout='5s'")
    c.exec_driver_sql("SET LOCAL statement_timeout='30s'")
    c.exec_driver_sql("LOCK TABLE service_requests IN SHARE ROW EXCLUSIVE MODE")
    if c.exec_driver_sql("SELECT source_key FROM data_sources").scalars().all() != [SOURCE]:
        raise ValueError("unexpected source registry")
    grouped = defaultdict(list)
    audit = []
    accepted = []

    def record(line: int, key: str | None, action: str, reason: str) -> None:
        audit.append({**args, "line": line, "key": key, "action": action, "reason": reason})

    bad = set()
    for line, raw in enumerate(rows):
        try:
            row = mapped(raw)
        except Invalid as e:
            key = raw.get("unique_key") or None
            if key:
                bad.add(key)
            record(line, key, "reject", str(e))
            continue
        grouped[row["external_request_id"]].append((line, row))
    old = {
        r["external_request_id"]: r
        for r in c.exec_driver_sql(STORED, {**args, "keys": list(grouped)}).mappings()
    }
    for key, items in grouped.items():
        _, row = items[0]
        if key in bad or any(other != row for _, other in items):
            for line, _ in items:
                record(line, key, "conflict", "ambiguous_batch")
            continue
        action, reason = classify(row, part["observed"], old.get(key))
        record(items[0][0], key, action, reason)
        for line, _ in items[1:]:
            record(line, key, "duplicate", "identical_in_batch")
        if action in ("insert", "update"):
            accepted.append({**row, "source_observed_at": part["observed"]})
    if accepted:
        inserts = sum(entry["action"] == "insert" for entry in audit)
        if month is not None:
            # A session-local permit is installed only after source coverage, budget,
            # pilot identity and resource checks. Never grant via a caller's row limit.
            month.bind(root, m["spec"])
            permit = c.exec_driver_sql(
                "SELECT manifest_hash FROM pg_temp.campaign_permit"
            ).scalar_one()
            if permit != part["manifest_hash"]:
                raise ValueError("month not admitted")
        elif (
            c.exec_driver_sql("SELECT count(*) FROM service_requests").scalar_one() + inserts
            > MAX_ROWS
        ):
            raise ValueError("review required before expanding bounded data storage")
        c.exec_driver_sql((SQL / "02_stg.sql").read_text())
        c.exec_driver_sql(
            "INSERT INTO pg_temp.incoming ("
            + ",".join(STAGED)
            + ") VALUES ("
            + ",".join(f"%({k})s" for k in STAGED)
            + ")",
            accepted,
        )
        for name in ("03b_agencies.sql", "03c_categories.sql", "03d_requests.sql"):
            result = c.exec_driver_sql((SQL / name).read_text(), args)
        if result.rowcount != len(accepted):
            raise ValueError("fact write reconciliation failed")
    c.exec_driver_sql(
        "INSERT INTO etl_v2.decisions VALUES "
        "(%(capture)s,%(page)s,%(line)s,%(key)s,%(action)s,%(reason)s)",
        audit,
    )
    c.exec_driver_sql(
        "UPDATE etl_v2.parts SET accepted=true WHERE capture=%(capture)s AND page=%(page)s", args
    )


def ingest(
    c: Connection,
    root: Path,
    *,
    month: Month | None = None,
    guard: Callable[[], None] | None = None,
) -> dict:
    m = land(c, root, month=month, guard=guard)
    for i in range(len(m["pages"])):
        if guard:
            guard()
        with batch(c, m["capture"], i, "accept"):
            accept_page(c, m, i, root, month)
    return m


def main() -> None:
    a = argparse.ArgumentParser(description=__doc__)
    a.add_argument("--dir", required=True, type=Path)
    root = a.parse_args().dir
    with target() as c:
        print("Accepted capture:", ingest(c, root)["capture"])


if __name__ == "__main__":
    main()
