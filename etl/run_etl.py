"""Run the staging and core load against the project database.

Usage:
    NYC311_DB_PASSWORD=... python -m etl.run_etl --mapping-version 0001_nyc311_snapshot+etl-1.0.0
"""

from __future__ import annotations

import argparse
from pathlib import Path

import psycopg
from psycopg import pq

from etl.config import load_settings

SQL_DIR = Path(__file__).resolve().parent / "sql"
SOURCE_KEY = "nyc-open-data:erm2-nwe9"
DATASET_URL = "https://data.cityofnewyork.us/d/erm2-nwe9"


def execute_script(connection: psycopg.Connection, name: str) -> None:
    """Execute a parameter-free SQL file, allowing multiple statements."""
    script = (SQL_DIR / name).read_text(encoding="utf-8")
    result = connection.pgconn.exec_(script.encode("utf-8"))
    if result.status != pq.ExecStatus.COMMAND_OK:
        raise RuntimeError(f"{name} failed: {result.error_message.decode(errors='replace')}")


def record_run(connection: psycopg.Connection, mapping_version: str) -> int:
    """Create the manifest table when missing and open a run row."""
    connection.execute("CREATE SCHEMA IF NOT EXISTS etl")
    connection.execute(
        """
        CREATE TABLE IF NOT EXISTS etl.load_runs (
            run_id          bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
            started_at      timestamptz NOT NULL,
            finished_at     timestamptz,
            mapping_version text NOT NULL,
            rows_raw        bigint,
            rows_stg        bigint,
            rows_loaded     bigint,
            stats           jsonb,
            status          text NOT NULL DEFAULT 'running'
        )
        """
    )
    row = connection.execute(
        "INSERT INTO etl.load_runs (started_at, mapping_version) "
        "VALUES (now(), %s) RETURNING run_id",
        (mapping_version,),
    ).fetchone()
    return int(row[0])


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--mapping-version", default="0001_nyc311_snapshot+etl-1.0.0", help="reviewed mapping id"
    )
    args = parser.parse_args()

    settings = load_settings()
    with psycopg.connect(settings.dsn, autocommit=True) as connection:
        run_id = record_run(connection, args.mapping_version)
        execute_script(connection, "02_stg.sql")
        connection.execute(
            SQL_DIR.joinpath("03a_source.sql").read_text(encoding="utf-8"),
            {"source_key": SOURCE_KEY, "dataset_url": DATASET_URL},
        )
        connection.execute(
            SQL_DIR.joinpath("03b_agencies.sql").read_text(encoding="utf-8"),
            {"source_key": SOURCE_KEY},
        )
        connection.execute(SQL_DIR.joinpath("03c_categories.sql").read_text(encoding="utf-8"))
        connection.execute(
            SQL_DIR.joinpath("03d_requests.sql").read_text(encoding="utf-8"),
            {"source_key": SOURCE_KEY, "mapping_version": args.mapping_version},
        )
        execute_script(connection, "04_analyze.sql")
        connection.execute(
            "UPDATE etl.load_runs SET finished_at = now(), status = 'ok' WHERE run_id = %s",
            (run_id,),
        )
    print(f"etl run {run_id} finished with mapping {args.mapping_version}")


if __name__ == "__main__":
    main()
