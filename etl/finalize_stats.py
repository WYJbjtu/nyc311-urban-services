"""Single-pass statistics for the loaded facts, written to the load manifest.

Usage:
    NYC311_DB_PASSWORD=... python -m etl.finalize_stats
"""

from __future__ import annotations

import json
from pathlib import Path

import psycopg

from etl.config import load_settings

REPORT = Path(__file__).resolve().parent / "reports" / "etl_stats.json"

STG_SQL = """
SELECT count(*)                                             AS rows_stg,
       count(*) FILTER (WHERE flag_missing_key)             AS missing_key,
       count(*) FILTER (WHERE flag_dup_key)                 AS duplicate_key,
       count(*) FILTER (WHERE flag_bad_created)             AS bad_created,
       count(*) FILTER (WHERE flag_bad_closed)              AS bad_closed,
       count(*) FILTER (WHERE flag_bad_resolution)          AS bad_resolution,
       count(*) FILTER (WHERE flag_bad_zip)                 AS bad_zip,
       count(*) FILTER (WHERE flag_geo_invalid)             AS geo_invalid,
       count(*) FILTER (WHERE flag_geo_outside_nyc)         AS geo_outside_nyc,
       count(*) FILTER (WHERE flag_geo_mismatch)            AS geo_mismatch
FROM stg.nyc311_clean
"""

CORE_SQL = """
SELECT count(*) AS requests,
       count(*) FILTER (WHERE created_at IS NULL)                       AS no_created,
       count(*) FILTER (WHERE position IS NULL)                         AS no_position,
       count(*) FILTER (WHERE category_id IS NULL)                      AS unclassified,
       count(*) FILTER (WHERE agency_code IS NULL)                      AS no_agency,
       count(*) FILTER (WHERE closed_at IS NOT NULL AND created_at IS NOT NULL
                         AND closed_at < created_at)                    AS close_before_created,
       count(*) FILTER (WHERE status = 'Closed' AND closed_at IS NULL)   AS closed_without_date,
       count(*) FILTER (WHERE status <> 'Closed' AND closed_at IS NOT NULL) AS not_closed_with_date,
       min(created_at)                                                  AS min_created,
       max(created_at)                                                  AS max_created
FROM service_requests
"""

STG_COLUMNS = [
    "rows_stg",
    "missing_key",
    "duplicate_key",
    "bad_created",
    "bad_closed",
    "bad_resolution",
    "bad_zip",
    "geo_invalid",
    "geo_outside_nyc",
    "geo_mismatch",
]
CORE_COLUMNS = [
    "requests",
    "no_created",
    "no_position",
    "unclassified",
    "no_agency",
    "close_before_created",
    "closed_without_date",
    "not_closed_with_date",
    "min_created",
    "max_created",
]


def main() -> None:
    settings = load_settings()
    with psycopg.connect(settings.dsn, autocommit=True) as connection:
        connection.execute("SET statement_timeout = '20min'")
        raw_rows = int(
            connection.execute("SELECT coalesce(sum(rows), 0) FROM raw.loaded_files").fetchone()[0]
        )
        staging = dict(zip(STG_COLUMNS, connection.execute(STG_SQL).fetchone(), strict=True))
        core = dict(zip(CORE_COLUMNS, connection.execute(CORE_SQL).fetchone(), strict=True))
        agencies = connection.execute("SELECT count(*) FROM agencies").fetchone()[0]
        categories = connection.execute("SELECT count(*) FROM categories").fetchone()[0]

        stats = {
            "rows_raw": raw_rows,
            **{key: int(value) for key, value in staging.items()},
            "core_requests": int(core["requests"]),
            "unclassified": int(core["unclassified"]),
            "no_agency": int(core["no_agency"]),
            "no_position": int(core["no_position"]),
            "no_created": int(core["no_created"]),
            "close_before_created": int(core["close_before_created"]),
            "closed_without_date": int(core["closed_without_date"]),
            "not_closed_with_date": int(core["not_closed_with_date"]),
            "min_created": str(core["min_created"]),
            "max_created": str(core["max_created"]),
            "agencies": int(agencies),
            "categories": int(categories),
        }
        connection.execute(
            """
            UPDATE etl.load_runs
            SET finished_at = now(), rows_raw = %s, rows_stg = %s, rows_loaded = %s,
                stats = %s, status = 'ok'
            WHERE run_id = (SELECT max(run_id) FROM etl.load_runs)
            """,
            (stats["rows_raw"], stats["rows_stg"], stats["core_requests"], json.dumps(stats)),
        )

    REPORT.parent.mkdir(parents=True, exist_ok=True)
    REPORT.write_text(json.dumps(stats, indent=2), encoding="utf-8")
    print(json.dumps(stats, indent=2))
    print(f"wrote {REPORT}")


if __name__ == "__main__":
    main()
