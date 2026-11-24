"""Ingest a reviewed capture, reconcile it, then replay and verify the entire population."""

import argparse
import json
import time
from pathlib import Path

from sqlalchemy import Connection

from benchmarks.collect_storage import relation_sizes
from etl.config import target
from etl.fetch_nyc311 import atomic
from etl.run_dq import report
from etl.run_etl import ingest

FINGERPRINT = (
    "SELECT md5(string_agg(md5(row_to_json(r)::text),'' ORDER BY request_id)) "
    "FROM service_requests r"
)


def validate(c: Connection, root: Path) -> dict:
    with c.begin():
        before = c.exec_driver_sql("SELECT pg_database_size(current_database())").scalar_one()
    started = time.perf_counter()
    ingest(c, root)
    elapsed = time.perf_counter() - started
    dq = report(c, root)
    if dq["status"] != "passed":
        raise ValueError("capture failed quality gate")
    with c.begin():
        checksum = c.exec_driver_sql(FINGERPRINT).scalar_one()
    ingest(c, root)
    with c.begin():
        if c.exec_driver_sql(FINGERPRINT).scalar_one() != checksum:
            raise ValueError("replay changed facts")
        normalized = relation_sizes(
            c, ["service_requests", "agencies", "categories", "data_sources"]
        )
        after = c.exec_driver_sql("SELECT pg_database_size(current_database())").scalar_one()
        etl_bytes = c.exec_driver_sql(
            "SELECT sum(pg_total_relation_size(oid)) FROM pg_class "
            "WHERE relnamespace='etl_v2'::regnamespace AND relkind='r'"
        ).scalar_one()
    if report(c, root) != dq:
        raise ValueError("replay changed capture reconciliation")
    return dict(
        dq,
        ingest_seconds=elapsed,
        population_digest=checksum,
        replay_unchanged=True,
        database_bytes_before=before,
        database_bytes_after=after,
        normalized=normalized,
        etl_relation_bytes=int(etl_bytes),
    )


def main() -> None:
    a = argparse.ArgumentParser(description=__doc__)
    a.add_argument("--dir", required=True, type=Path)
    a.add_argument("--output", required=True, type=Path)
    args = a.parse_args()
    with target() as c:
        r = validate(c, args.dir)
    atomic(args.output, (json.dumps(r, indent=2, default=str) + "\n").encode())
    print(r["status"])


if __name__ == "__main__":
    main()
