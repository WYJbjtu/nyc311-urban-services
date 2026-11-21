"""Run reproducible read-only query benchmarks against the project database.

Example (from the repository root):
    uv run --locked --env-file .env python benchmarks/run_benchmark.py \
        --repetitions 5 --output benchmarks/results/baseline.json

The runner never creates application tables, downloads data, or changes indexes.
Candidate index experiments must be applied and removed explicitly by the owner
of the database before running this script.
"""

import argparse
import json
import os
import statistics
import time
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import psycopg
from psycopg.conninfo import make_conninfo

from benchmarks.query_contracts import QUERY_CONTRACTS, QueryContract, contracts_by_name


def project_conninfo() -> str:
    """Build the project-local connection string without using generic DB env vars."""

    password = os.environ["NYC311_DB_PASSWORD"]
    port = os.getenv("NYC311_DB_PORT", "15439")
    return make_conninfo(
        host="127.0.0.1",
        port=int(port),
        dbname="nyc311",
        user="nyc311_local",
        password=password,
    )


def explain_query(conn: psycopg.Connection[Any], contract: QueryContract) -> dict[str, Any]:
    """Collect PostgreSQL's machine-readable execution plan without changing data."""

    with conn.cursor() as cursor:
        cursor.execute(
            "EXPLAIN (ANALYZE, BUFFERS, FORMAT JSON) " + contract.sql,
            contract.parameters,
        )
        return cursor.fetchone()[0][0]


def run_once(conn: psycopg.Connection[Any], contract: QueryContract) -> dict[str, Any]:
    """Execute one query and retain only a bounded result summary."""

    started = time.perf_counter()
    with conn.cursor() as cursor:
        cursor.execute(contract.sql, contract.parameters)
        rows = cursor.fetchmany(1000)
        result_count = len(rows)
        while cursor.fetchone() is not None:
            result_count += 1
    elapsed_ms = (time.perf_counter() - started) * 1000
    plan = explain_query(conn, contract)
    return {
        "elapsed_ms": round(elapsed_ms, 3),
        "result_count": result_count,
        "planning_ms": plan.get("Planning Time"),
        "execution_ms": plan.get("Execution Time"),
        "shared_hit_blocks": plan["Plan"].get("Shared Hit Blocks"),
        "shared_read_blocks": plan["Plan"].get("Shared Read Blocks"),
        "plan": plan,
    }


def database_fingerprint(conn: psycopg.Connection[Any]) -> dict[str, Any]:
    """Capture versions and accepted-row counts for the benchmark manifest."""

    with conn.cursor() as cursor:
        cursor.execute("SELECT version(), postgis_full_version()")
        postgres_version, postgis_version = cursor.fetchone()
        cursor.execute("SELECT COUNT(*) FROM service_requests")
        request_count = cursor.fetchone()[0]
    return {
        "postgres_version": postgres_version,
        "postgis_version": postgis_version,
        "service_request_count": request_count,
    }


def selected_contracts(names: list[str] | None) -> tuple[QueryContract, ...]:
    if not names:
        return QUERY_CONTRACTS
    by_name = contracts_by_name()
    unknown = sorted(set(names) - set(by_name))
    if unknown:
        raise ValueError(f"Unknown query contract(s): {', '.join(unknown)}")
    return tuple(by_name[name] for name in names)


def benchmark(contracts: tuple[QueryContract, ...], repetitions: int) -> dict[str, Any]:
    if repetitions < 1:
        raise ValueError("--repetitions must be at least 1")
    with psycopg.connect(project_conninfo()) as conn:
        fingerprint = database_fingerprint(conn)
        query_results: dict[str, Any] = {}
        for contract in contracts:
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
