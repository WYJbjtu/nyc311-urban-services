"""Run reproducible read-only query benchmarks against the project database.

Example (from the repository root):
    uv run --locked --env-file .env python -m benchmarks.run_benchmark \
        --repetitions 5 --output benchmarks/results/baseline.json

The runner never creates application tables, downloads data, or changes indexes.
Candidate index experiments must be applied and removed explicitly by the owner
of the database before running this script.
"""

import argparse
import json
import statistics
import time
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from sqlalchemy import Connection

from backend.app.db.migration_target import project_connection
from benchmarks.query_contracts import QUERY_CONTRACTS, QueryContract, contracts_by_name


def explain_query(conn: Connection, contract: QueryContract) -> dict[str, Any]:
    """Collect PostgreSQL's machine-readable execution plan without changing data."""

    return conn.exec_driver_sql(
        "EXPLAIN (ANALYZE, BUFFERS, FORMAT JSON) " + contract.sql,
        contract.parameters,
    ).scalar_one()[0]


def run_once(conn: Connection, contract: QueryContract) -> dict[str, Any]:
    """Execute one query and retain only a bounded result summary."""

    started = time.perf_counter()
    with conn.exec_driver_sql(contract.sql, contract.parameters) as result:
        result_count = sum(1 for _ in result)
    elapsed_ms = (time.perf_counter() - started) * 1000
    plan = explain_query(conn, contract)
    return {
        "elapsed_ms": round(elapsed_ms, 3),
        "result_count": result_count,
        "planning_ms": plan.get("Planning Time"),
        "execution_ms": plan.get("Execution Time"),
        "shared_hit_blocks": plan["Plan"].get("Shared Hit Blocks"),
        "shared_read_blocks": plan["Plan"].get("Shared Read Blocks"),
        "local_hit_blocks": plan["Plan"].get("Local Hit Blocks"),
        "local_read_blocks": plan["Plan"].get("Local Read Blocks"),
        "plan": plan,
    }


def database_fingerprint(conn: Connection) -> dict[str, Any]:
    """Capture versions and accepted-row counts for the benchmark manifest."""

    postgres_version, postgis_version = conn.exec_driver_sql(
        "SELECT version(), postgis_full_version()"
    ).one()
    request_count = conn.exec_driver_sql(
        "SELECT COUNT(*) FROM public.service_requests"
    ).scalar_one()
    return {
        "postgres_version": postgres_version,
        "postgis_version": postgis_version,
        "service_request_count": request_count,
    }


def selected_contracts(names: list[str] | None) -> tuple[QueryContract, ...]:
    if not names:
        return tuple(c for c in QUERY_CONTRACTS if c.name != "q5_radius_search")
    if "q5_radius_search" in names:
        raise ValueError("Use the explicitly approved, redacted layout comparison for q5")
    by_name = contracts_by_name()
    unknown = sorted(set(names) - set(by_name))
    if unknown:
        raise ValueError(f"Unknown query contract(s): {', '.join(unknown)}")
    return tuple(by_name[name] for name in names)


def benchmark(contracts: tuple[QueryContract, ...], repetitions: int) -> dict[str, Any]:
    if repetitions < 1:
        raise ValueError("--repetitions must be at least 1")
    with project_connection() as conn:
        conn.exec_driver_sql("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
        fingerprint = database_fingerprint(conn)
        query_results: dict[str, Any] = {}
        for contract in contracts:
            conn.exec_driver_sql(contract.sql, contract.parameters).all()
            runs = [run_once(conn, contract) for _ in range(repetitions)]
            timings = [run["elapsed_ms"] for run in runs]
            query_results[contract.name] = {
                "description": contract.description,
                "parameters": contract.parameters,
                "repetitions": runs,
                "median_elapsed_ms": round(statistics.median(timings), 3),
                "min_elapsed_ms": round(min(timings), 3),
                "max_elapsed_ms": round(max(timings), 3),
            }
    return {
        "captured_at_utc": datetime.now(UTC).isoformat(timespec="seconds"),
        "database": fingerprint,
        "query_results": query_results,
    }


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repetitions", type=int, default=5)
    parser.add_argument("--query", action="append", dest="queries")
    parser.add_argument("--output", type=Path)
    return parser.parse_args()


def main() -> None:
    args = parse_args()
    result = benchmark(selected_contracts(args.queries), args.repetitions)
    rendered = json.dumps(result, indent=2, sort_keys=True, default=str) + "\n"
    if args.output:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(rendered, encoding="utf-8")
    else:
        print(rendered, end="")


if __name__ == "__main__":
    main()
