"""Data-quality checks for the NYC 311 load (single pass where possible).

Usage:
    NYC311_DB_PASSWORD=... python -m etl.run_dq
"""

from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path

import psycopg

from etl.config import load_settings

REPORTS = Path(__file__).resolve().parent / "reports"

STG_SQL = """
SELECT count(*) AS rows_stg,
       count(*) FILTER (WHERE flag_missing_key)     AS missing_key,
       count(*) FILTER (WHERE flag_dup_key)         AS duplicate_key,
       count(*) FILTER (WHERE flag_geo_invalid)     AS geo_invalid,
       count(*) FILTER (WHERE flag_bad_zip)         AS bad_zip
FROM stg.nyc311_clean
"""

CORE_SQL = """
SELECT count(*) AS requests,
       count(*) FILTER (WHERE created_at IS NULL)                    AS no_created,
       count(*) FILTER (WHERE position IS NULL)                      AS no_position,
       count(*) FILTER (WHERE category_id IS NULL)                   AS unclassified,
       count(*) FILTER (WHERE agency_code IS NULL)                   AS no_agency,
       count(*) FILTER (WHERE closed_at IS NOT NULL AND created_at IS NOT NULL
                         AND closed_at < created_at)                 AS close_before_created,
       count(*) FILTER (WHERE status = 'Closed' AND closed_at IS NULL) AS closed_without_date,
       count(*) FILTER (WHERE status <> 'Closed' AND closed_at IS NOT NULL)
                                                                     AS not_closed_with_date,
       min(created_at), max(created_at)
FROM service_requests
"""


def main() -> None:
    settings = load_settings()
    with psycopg.connect(settings.dsn, autocommit=True) as connection:
        connection.execute("SET statement_timeout = '15min'")
        raw_rows = int(
            connection.execute("SELECT coalesce(sum(rows), 0) FROM raw.loaded_files").fetchone()[0]
        )
        staging = dict(
            zip(
                ["rows_stg", "missing_key", "duplicate_key", "geo_invalid", "bad_zip"],
                connection.execute(STG_SQL).fetchone(),
                strict=True,
            )
        )
        core = connection.execute(CORE_SQL).fetchone()
        duplicates = connection.execute(
            """
            SELECT count(*) FROM (
                SELECT source_id, external_request_id
                FROM service_requests
                GROUP BY 1, 2 HAVING count(*) > 1
            ) duplicated
            """
        ).fetchone()[0]
        agency_orphans = connection.execute(
            """
            SELECT count(*) FROM service_requests AS requests
            WHERE requests.agency_code IS NOT NULL AND NOT EXISTS (
                SELECT 1 FROM agencies
                WHERE agencies.source_id = requests.source_id
                  AND agencies.agency_code = requests.agency_code
            )
            """
        ).fetchone()[0]
        category_orphans = connection.execute(
            """
            SELECT count(*) FROM service_requests AS requests
            WHERE requests.category_id IS NOT NULL AND NOT EXISTS (
                SELECT 1 FROM categories WHERE categories.category_id = requests.category_id
            )
            """
        ).fetchone()[0]
        blank_labels = connection.execute(
            "SELECT count(*) FROM categories WHERE category_label !~ '[^[:space:]]'"
        ).fetchone()[0]
        statuses = connection.execute(
            "SELECT count(DISTINCT status) FROM service_requests WHERE status IS NOT NULL"
        ).fetchone()[0]

    checks = [
        (
            "T01_row_reconciliation",
            "raw = staging row count",
            "error",
            raw_rows == staging["rows_stg"],
            staging["rows_stg"],
            raw_rows,
        ),
        (
            "T02_missing_external_id",
            "no missing request id",
            "error",
            staging["missing_key"] == 0,
            staging["missing_key"],
            0,
        ),
        ("T03_duplicate_key", "composite key unique", "error", duplicates == 0, duplicates, 0),
        (
            "T04_fk_agencies",
            "agency foreign keys resolve",
            "error",
            agency_orphans == 0,
            agency_orphans,
            0,
        ),
        (
            "T05_fk_categories",
            "category foreign keys resolve",
            "error",
            category_orphans == 0,
            category_orphans,
            0,
        ),
        ("T06_created_missing", "missing created_at", "info", None, int(core[1]), None),
        ("T07_close_before_created", "closed before created", "info", None, int(core[5]), None),
        ("T08_position_null", "null positions", "info", None, int(core[2]), None),
        (
            "T09_invalid_geo_leak",
            "invalid coordinates stored",
            "error",
            int(core[2]) == int(staging["geo_invalid"]),
            int(core[2]),
            int(staging["geo_invalid"]),
        ),
        ("T10_zip_format", "non 5-digit ZIP", "info", None, int(staging["bad_zip"]), None),
        ("T11_blank_labels", "blank category labels", "error", blank_labels == 0, blank_labels, 0),
        ("T12_status_vocab", "distinct status values", "info", None, int(statuses), None),
    ]

    payload = {
        "generated_at": datetime.now(UTC).isoformat(timespec="seconds"),
        "raw_rows": raw_rows,
        "staging": staging,
        "core": {
            "requests": int(core[0]),
            "no_created": int(core[1]),
            "no_position": int(core[2]),
            "unclassified": int(core[3]),
            "no_agency": int(core[4]),
            "close_before_created": int(core[5]),
            "closed_without_date": int(core[6]),
            "not_closed_with_date": int(core[7]),
            "min_created": str(core[8]),
            "max_created": str(core[9]),
        },
        "checks": [
            {
                "key": key,
                "title": title,
                "severity": severity,
                "passed": passed,
                "actual": actual,
                "expected": expected,
            }
            for key, title, severity, passed, actual, expected in checks
        ],
    }

    REPORTS.mkdir(parents=True, exist_ok=True)
    (REPORTS / "dq_results.json").write_text(json.dumps(payload, indent=2), encoding="utf-8")

    lines = [
        "# NYC 311 data-quality report",
        "",
        f"Generated: {payload['generated_at']}",
        "",
        "| Metric | Value |",
        "| --- | ---: |",
        f"| raw rows | {raw_rows:,} |",
        f"| staging rows | {int(staging['rows_stg']):,} |",
        f"| loaded requests | {int(core[0]):,} |",
        f"| missing created_at | {int(core[1]):,} |",
        f"| null positions | {int(core[2]):,} |",
        f"| unclassified | {int(core[3]):,} |",
        f"| no agency | {int(core[4]):,} |",
        "",
        "| Check | Severity | Actual | Expected | Result |",
        "| --- | --- | ---: | ---: | --- |",
    ]
    for check in payload["checks"]:
        result = "PASS" if check["passed"] else ("INFO" if check["passed"] is None else "FAIL")
        expected = "—" if check["expected"] is None else check["expected"]
        lines.append(
            f"| {check['key']} | {check['severity']} | {check['actual']} | {expected} | {result} |"
        )
    lines += ["", "Info checks are reported, not enforced."]
    (REPORTS / "data_quality_report.md").write_text("\n".join(lines), encoding="utf-8")
    print("\n".join(lines))
    print(f"wrote {REPORTS / 'data_quality_report.md'}")


if __name__ == "__main__":
    main()
