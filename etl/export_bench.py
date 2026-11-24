"""Build deterministic benchmark tiers for Member 3.

Each tier is a deterministic pseudo-random sample (md5 of the source key), so the
same request ids are selected on every machine. Two tables are produced per tier:

* ``bench.sr_<n>``   normalized copy with dimension labels joined;
* ``bench.flat_<n>`` the same rows with labels repeated (flat baseline).

Usage:
    NYC311_DB_PASSWORD=... python -m etl.export_bench
    NYC311_DB_PASSWORD=... python -m etl.export_bench --csv
"""

from __future__ import annotations

import argparse
import json
import time
from pathlib import Path

import psycopg

from etl.config import load_settings

REPORTS = Path(__file__).resolve().parent / "reports"
CSV_DIR = Path("data/bench")
TIERS = (100_000, 1_000_000, 3_000_000)

SELECT_TEMPLATE = """
SELECT requests.request_id, requests.source_id, requests.external_request_id,
       requests.agency_code, agencies.display_name AS agency_display_name,
       requests.reported_agency_name, requests.category_id,
       categories.category_label, requests.category_detail, requests.status,
       requests.created_at, requests.closed_at, requests.resolution_action_updated_at,
       requests.administrative_area, requests.community_board, requests.postal_code,
       requests.submission_channel,
       ST_X(requests.position::geometry) AS lon, ST_Y(requests.position::geometry) AS lat,
       requests.mapping_version
FROM service_requests AS requests
LEFT JOIN agencies
       ON agencies.source_id = requests.source_id AND agencies.agency_code = requests.agency_code
LEFT JOIN categories ON categories.category_id = requests.category_id
ORDER BY md5(requests.external_request_id)
LIMIT {tier}
"""


def export_csv(connection: psycopg.Connection, table: str, path: Path) -> None:
    """Write one bench table to CSV (kept outside the repository by gitignore)."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with connection.cursor() as cursor, path.open("wb") as handle:
        copy_sql = f"COPY (SELECT * FROM {table}) TO STDOUT WITH (FORMAT csv, HEADER true)"
        with cursor.copy(copy_sql) as copy:
            for block in copy:
                handle.write(block)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--csv", action="store_true", help="also write CSV copies under data/bench")
    args = parser.parse_args()

    settings = load_settings()
    summary = []
    with psycopg.connect(settings.dsn, autocommit=True) as connection:
        connection.execute("CREATE SCHEMA IF NOT EXISTS bench")
        for tier in TIERS:
            started = time.time()
            query = SELECT_TEMPLATE.format(tier=tier)
            connection.execute(f"DROP TABLE IF EXISTS bench.sr_{tier}")
            connection.execute(f"CREATE TABLE bench.sr_{tier} AS {query}")
            connection.execute(f"ALTER TABLE bench.sr_{tier} ADD PRIMARY KEY (request_id)")
            index_sql = (
                f"CREATE INDEX ix_sr_{tier}_created ON bench.sr_{tier} "
                "(created_at DESC, request_id DESC)"
            )
            connection.execute(index_sql)
            connection.execute(f"DROP TABLE IF EXISTS bench.flat_{tier}")
            connection.execute(f"CREATE TABLE bench.flat_{tier} AS SELECT * FROM bench.sr_{tier}")
            stats = connection.execute(
                f"""
                SELECT count(*), min(created_at), max(created_at),
                       count(DISTINCT agency_code), count(DISTINCT category_label)
                FROM bench.sr_{tier}
                """
            ).fetchone()
            if args.csv:
                export_csv(connection, f"bench.sr_{tier}", CSV_DIR / f"sr_{tier}.csv")
            summary.append(
                {
                    "tier": tier,
                    "rows": int(stats[0]),
                    "min_created": str(stats[1]),
                    "max_created": str(stats[2]),
                    "agencies": int(stats[3]),
                    "categories": int(stats[4]),
                    "seconds": round(time.time() - started, 1),
                }
            )
            print(summary[-1], flush=True)

    REPORTS.mkdir(parents=True, exist_ok=True)
    (REPORTS / "bench_summary.json").write_text(json.dumps(summary, indent=2), encoding="utf-8")
    print(f"wrote {REPORTS / 'bench_summary.json'}")


if __name__ == "__main__":
    main()
