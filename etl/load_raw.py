"""Land NYC 311 CSV parts into ``raw.nyc311_raw`` without transformation.

Every source column is stored as text; two provenance columns record the part
file and the fetch instant (the file's modification time). ``raw.loaded_files``
makes the loader idempotent: a part already loaded with the same size is skipped.
"""

from __future__ import annotations

import argparse
import csv
import time
from datetime import UTC, datetime
from pathlib import Path

import psycopg
from psycopg import sql

from etl.config import load_settings

CHUNK = 1 << 20
RECENT_SECONDS = 90


def read_header(path: Path) -> list[str]:
    """Return the column names of the first CSV part."""
    with path.open(encoding="utf-8", newline="") as handle:
        return next(csv.reader(handle))


def ensure_raw_schema(connection: psycopg.Connection, columns: list[str]) -> None:
    """Create the raw schema, provenance tables and per-row tagging trigger."""
    column_defs = sql.SQL(",\n    ").join(
        sql.SQL("{} text").format(sql.Identifier(name)) for name in columns
    )
    with connection.cursor() as cursor:
        cursor.execute("CREATE SCHEMA IF NOT EXISTS raw")
        cursor.execute(
            """
            CREATE TABLE IF NOT EXISTS raw.loaded_files (
                file_name  text PRIMARY KEY,
                size_bytes bigint NOT NULL,
                rows       bigint NOT NULL,
                seconds    double precision NOT NULL,
                loaded_at  timestamptz NOT NULL DEFAULT now()
            )
            """
        )
        cursor.execute(
            sql.SQL(
                """
                CREATE TABLE IF NOT EXISTS raw.nyc311_raw (
                    {},
                    _source_file text,
                    _observed_at timestamptz,
                    _loaded_at   timestamptz NOT NULL DEFAULT now()
                )
                """
            ).format(column_defs)
        )
        cursor.execute(
            """
            CREATE OR REPLACE FUNCTION raw.tag_source() RETURNS trigger AS $fn$
            BEGIN
                IF NEW._source_file IS NULL THEN
                    NEW._source_file := current_setting('raw.source_file', true);
                END IF;
                IF NEW._observed_at IS NULL THEN
                    NEW._observed_at := current_setting('raw.observed_at', true)::timestamptz;
                END IF;
                RETURN NEW;
            END; $fn$ LANGUAGE plpgsql
            """
        )
        cursor.execute("DROP TRIGGER IF EXISTS trg_tag_source ON raw.nyc311_raw")
        cursor.execute(
            """
            CREATE TRIGGER trg_tag_source BEFORE INSERT ON raw.nyc311_raw
            FOR EACH ROW EXECUTE FUNCTION raw.tag_source()
            """
        )
    connection.commit()


def already_loaded(connection: psycopg.Connection, name: str, size: int) -> bool:
    """Return True when the same file name and size were loaded before."""
    row = connection.execute(
        "SELECT size_bytes FROM raw.loaded_files WHERE file_name = %s", (name,)
    ).fetchone()
    return bool(row and row[0] == size)


def load_part(connection: psycopg.Connection, path: Path, columns: list[str]) -> tuple[int, float]:
    """COPY one part into the raw table and record it in the manifest."""
    started = time.time()
    observed_at = datetime.fromtimestamp(path.stat().st_mtime, tz=UTC)
    with connection.cursor() as cursor:
        cursor.execute("SELECT set_config('raw.source_file', %s, true)", (path.name,))
        cursor.execute("SELECT set_config('raw.observed_at', %s, true)", (observed_at.isoformat(),))

    rows = 0
    with path.open(encoding="utf-8", newline="") as handle:
        handle.readline()
        copy_sql = sql.SQL("COPY raw.nyc311_raw ({}) FROM STDIN WITH (FORMAT csv, HEADER false)")
        with (
            connection.cursor() as cursor,
            cursor.copy(
                copy_sql.format(sql.SQL(", ").join(sql.Identifier(name) for name in columns))
            ) as copy,
        ):
            for chunk in iter(lambda: handle.read(CHUNK), ""):
                copy.write(chunk)
                rows += chunk.count("\n")

    seconds = time.time() - started
    with connection.cursor() as cursor:
        cursor.execute(
            """
            INSERT INTO raw.loaded_files (file_name, size_bytes, rows, seconds)
            VALUES (%s, %s, %s, %s)
            ON CONFLICT (file_name) DO UPDATE
            SET size_bytes = EXCLUDED.size_bytes, rows = EXCLUDED.rows,
                seconds = EXCLUDED.seconds, loaded_at = now()
            """,
            (path.name, path.stat().st_size, rows, seconds),
        )
    connection.commit()
    return rows, seconds


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dir", default="data/raw/nyc311")
    parser.add_argument("--limit", type=int, default=0, help="load at most N new parts")
    args = parser.parse_args()

    cutoff = time.time() - RECENT_SECONDS
    parts = [part for part in sorted(Path(args.dir).glob("*.csv")) if part.stat().st_mtime < cutoff]
    if not parts:
        raise SystemExit(f"no CSV parts under {args.dir}")

    columns = read_header(parts[0])
    settings = load_settings()
    loaded = 0
    with psycopg.connect(settings.dsn) as connection:
        ensure_raw_schema(connection, columns)
        for part in parts:
            if already_loaded(connection, part.name, part.stat().st_size):
                continue
            rows, seconds = load_part(connection, part, columns)
            loaded += 1
            print(f"{part.name}: {rows:,} rows in {seconds:.1f}s", flush=True)
            if args.limit and loaded >= args.limit:
                break
        total = connection.execute("SELECT count(*) FROM raw.nyc311_raw").fetchone()[0]
    print(f"loaded {loaded} new parts; raw.nyc311_raw now holds {total:,} rows")


if __name__ == "__main__":
    main()
