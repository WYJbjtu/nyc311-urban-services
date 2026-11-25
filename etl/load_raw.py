"""Land verified minimized pages, with original observation time and immutable identity."""

import argparse
from collections.abc import Callable
from pathlib import Path

from sqlalchemy import Connection

from etl.config import batch, target
from etl.fetch_nyc311 import canonical, digest, records, verified
from etl.month_scope import Month

DDL = """
CREATE SCHEMA IF NOT EXISTS etl_v2;
CREATE TABLE IF NOT EXISTS etl_v2.parts(
 capture uuid, page integer, manifest_hash text NOT NULL, checksum text NOT NULL,
 observed timestamptz NOT NULL, rows integer NOT NULL CHECK(rows>0),
 accepted boolean NOT NULL DEFAULT false, PRIMARY KEY(capture,page));
CREATE TABLE IF NOT EXISTS etl_v2.raw_rows(
 capture uuid,page integer,line integer,payload jsonb NOT NULL,PRIMARY KEY(capture,page,line),
 FOREIGN KEY(capture,page) REFERENCES etl_v2.parts);
CREATE TABLE IF NOT EXISTS etl_v2.decisions(
 capture uuid,page integer,line integer,external_key text,action text NOT NULL,
 reason text NOT NULL,PRIMARY KEY(capture,page,line),
 FOREIGN KEY(capture,page,line) REFERENCES etl_v2.raw_rows);
CREATE TABLE IF NOT EXISTS etl_v2.failures(capture uuid,page integer,
 failed_at timestamptz DEFAULT now(),phase text NOT NULL);
"""


def land(
    c: Connection,
    root: Path,
    *,
    month: Month | None = None,
    guard: Callable[[], None] | None = None,
) -> dict:
    m = verified(root, month=month)
    mh = digest(canonical(m))
    with c.begin():
        c.exec_driver_sql(DDL)
    for i, p in enumerate(m["pages"]):
        if guard:
            guard()
        args = {
            "capture": m["capture"],
            "page": i,
            "mh": mh,
            "sum": p["sha256"],
            "observed": p["observed_at"],
            "rows": p["rows"],
        }
        with batch(c, m["capture"], i, "raw"):
            data = (root / p["file"]).read_bytes()
            if digest(data) != p["sha256"]:
                raise ValueError("changed part")
            row = c.exec_driver_sql(
                """INSERT INTO etl_v2.parts(capture,page,manifest_hash,checksum,observed,rows)
                VALUES (%(capture)s,%(page)s,%(mh)s,%(sum)s,%(observed)s,%(rows)s)
                ON CONFLICT DO NOTHING RETURNING page""",
                args,
            ).first()
            if row is None:
                old = c.exec_driver_sql(
                    "SELECT manifest_hash FROM etl_v2.parts "
                    "WHERE capture=%(capture)s AND page=%(page)s",
                    args,
                ).scalar_one()
                if old != mh:
                    raise ValueError("capture identity collision")
                continue
            c.exec_driver_sql(
                "INSERT INTO etl_v2.raw_rows VALUES "
                "(%(capture)s,%(page)s,%(line)s,%(payload)s::jsonb)",
                [
                    {**args, "line": j, "payload": canonical(r).decode()}
                    for j, r in enumerate(records(data))
                ],
            )
    return m


def main() -> None:
    a = argparse.ArgumentParser(description=__doc__)
    a.add_argument("--dir", required=True, type=Path)
    root = a.parse_args().dir
    with target() as c:
        print("Verified raw pages:", len(land(c, root)["pages"]))


if __name__ == "__main__":
    main()
