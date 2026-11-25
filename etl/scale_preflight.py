"""Reproduce count-only capacity and overlap checks for the pilot -> 2025 transition."""

import argparse
import json
import shutil
import sqlite3
import subprocess
from contextlib import closing
from datetime import UTC, datetime
from pathlib import Path

from backend.app.db.migration_target import ROOT, docker, project_connection
from etl.acquisition_budget import LEDGER, LIMIT
from etl.fetch_nyc311 import atomic
from etl.fingerprint import ordered_digest

GIB = 1024**3
# Conservative planning allowances, not pilot extrapolations or PG reservations.
ALLOWANCES = {
    "source_files": 2,
    "raw_ledger_and_staging": 6,
    "normalized_and_indexes": 3,
    "wal": 6,
    "index_build_workspace": 2,
    "one_benchmark_tier": 8,
    "temp_workfiles": 4,
}
HEADROOM_GIB = 12


def capacity() -> dict:
    # Only inspect the project service, after project_connection attested the cluster.
    mount = docker("compose", "exec", "-T", "db", "df", "-Pk", "/var/lib/postgresql/data")
    volume_free = int(mount.splitlines()[-1].split()[3]) * 1024
    meminfo = {
        k: int(v.split()[0]) * 1024
        for k, v in (s.split(":", 1) for s in Path("/proc/meminfo").read_text().splitlines())
        if "kB" in v
    }
    engine = json.loads(
        docker("info", "--format", '{"cpus":{{.NCPU}},"memory_bytes":{{.MemTotal}}}')
    )
    limits = json.loads(
        docker(
            "inspect",
            "--format",
            '{"nano_cpus":{{.HostConfig.NanoCpus}},"memory_bytes":{{.HostConfig.Memory}}}',
            docker("compose", "ps", "-q", "db"),
        )
    )
    # Do not mistake a dynamically expanding Linux VHDX's virtual space for physical space.
    drives = json.loads(
        subprocess.check_output(
            [
                "powershell.exe",
                "-NoProfile",
                "-NonInteractive",
                "-Command",
                "Get-PSDrive -PSProvider FileSystem | Select-Object Name,Free | "
                "ConvertTo-Json -Compress",
            ],
            text=True,
            timeout=30,
        )
    )
    windows = {
        d["Name"]: d["Free"]
        for d in (drives if isinstance(drives, list) else [drives])
        if d["Free"] is not None
    }
    if not windows:
        raise ValueError("physical backing capacity unverified")
    wsl = shutil.disk_usage(ROOT)
    needed = (sum(ALLOWANCES.values()) + HEADROOM_GIB) * GIB
    return {
        "wsl_bytes": {
            "disk_free": wsl.free,
            "disk_total": wsl.total,
            "memory_total": meminfo["MemTotal"],
            "memory_available": meminfo["MemAvailable"],
            "swap_free": meminfo["SwapFree"],
        },
        "engine": engine,
        "container_limits": limits,
        "volume_free_bytes": volume_free,
        "windows_drive_free_bytes": windows,
        "planning_allowances_gib": ALLOWANCES,
        "extra_free_headroom_gib": HEADROOM_GIB,
        "required_initial_disk_bytes": needed,
        "initial_capacity_check": min(wsl.free, volume_free, *windows.values()) >= needed
        and meminfo["MemAvailable"] >= 4 * GIB
        and engine["memory_bytes"] >= 4 * GIB
        and (not limits["memory_bytes"] or limits["memory_bytes"] >= 4 * GIB),
    }


def inspect(plan: dict, pilot: dict) -> dict:
    with closing(sqlite3.connect(LEDGER.as_uri() + "?mode=ro", uri=True)) as ledger:
        budget = ledger.execute(
            "SELECT ceiling,reserved,attempts FROM budget WHERE id=1"
        ).fetchone()
    if budget != (LIMIT, 0, 0):
        raise ValueError("campaign already started or inconsistent ledger")
    with project_connection() as c, c.begin():
        c.exec_driver_sql("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
        c.exec_driver_sql("SET LOCAL statement_timeout='30s'")
        identity = (
            c.exec_driver_sql("""SELECT current_database() AS database,
            current_setting('server_version') AS postgres,postgis_lib_version() AS postgis,
            pg_database_size(current_database()) AS database_bytes,current_setting('work_mem')
            AS work_mem,current_setting('temp_file_limit') AS default_temp_file_limit,
            current_setting('temp_tablespaces') AS temp_tablespaces,
            current_setting('max_wal_size') AS max_wal_size,
            (SELECT sum(size)::bigint FROM pg_ls_waldir()) AS wal_directory_bytes,
            (SELECT temp_bytes FROM pg_stat_database WHERE datname=current_database())
            AS cumulative_temp_bytes""")
            .mappings()
            .one()
        )
        if (identity["database"], identity["postgres"], identity["postgis"]) != (
            "nyc311",
            "16.16",
            "3.7.0",
        ) or identity["temp_tablespaces"]:
            raise ValueError("unexpected version, database or temporary tablespace")
        if ordered_digest(c, "public.service_requests") != pilot["population_digest"]:
            raise ValueError("pilot population changed; cannot certify pre-acquisition overlap")
        n, inside = c.exec_driver_sql(
            """SELECT count(*),count(*) FILTER(WHERE created_at>=%s
            AND created_at<%s) FROM service_requests""",
            (plan["planned_start_inclusive"], plan["planned_end_exclusive"]),
        ).one()
        dims = {
            "day": ("created_at::date", "service_requests"),
            "month": ("date_trunc('month',created_at)::date", "service_requests"),
            "reported_area": ("administrative_area", "service_requests"),
            "agency": ("agency_code", "service_requests"),
            "category": (
                "category_label",
                "service_requests LEFT JOIN categories USING(category_id)",
            ),
        }
        coverage = {
            k: [
                dict(r)
                for r in c.exec_driver_sql(
                    f"SELECT {col} AS label,count(*) AS n FROM {rel} GROUP BY 1 ORDER BY 1"
                ).mappings()
            ]
            for k, (col, rel) in dims.items()
        }
        checks = (
            c.exec_driver_sql(
                """SELECT count(*) AS parts,sum(rows)::bigint AS landed,
            bool_and(accepted) AS all_accepted FROM etl_v2.parts WHERE capture=%s""",
                (pilot["capture"],),
            )
            .mappings()
            .one()
        )
        if (
            n != pilot["population"]["requests"]
            or not checks["all_accepted"]
            or checks["landed"] != pilot["downloaded"]
        ):
            raise ValueError("pilot landing no longer matches")
        resource = capacity()
    return {
        "kind": "pre-acquisition inspection",
        "measured_at_utc": datetime.now(UTC).isoformat(),
        "pilot_digest": pilot["population_digest"],
        "database": dict(identity),
        "capacity": resource,
        "durable_pilot_parts": dict(checks),
        "accepted_before": n,
        "existing_facts_inside_planned_dates": inside,
        "existing_facts_outside_planned_dates": n - inside,
        "pilot_aggregate_coverage": coverage,
        "observed_complete_months": [],
        "record_budget_reserved": budget[1],
        "record_page_attempts": budget[2],
        "new_request_records_acquired": 0,
        "new_facts_accepted": 0,
        "large_benchmark_tiers": {str(t): "not run" for t in (100_000, 1_000_000, 3_000_000)},
        "large_api_validation": "not run",
        "readiness": "not cleared for acquisition",
    }


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--plan", type=Path, required=True)
    p.add_argument("--output", type=Path, required=True)
    a = p.parse_args()
    pilot = json.loads((ROOT / "docs/evidence/ingestion.json").read_text())
    plan = json.loads(a.plan.read_text())
    result = inspect(plan, pilot)
    atomic(a.output, (json.dumps(result, default=str, indent=2) + "\n").encode())
    if not result["capacity"]["initial_capacity_check"]:
        raise SystemExit("capacity gate failed")


if __name__ == "__main__":
    main()
