"""Compare one authorized real tier or verify the API after campaign acceptance."""

import argparse
import asyncio
import hashlib
import json
import time
from pathlib import Path

from sqlalchemy.exc import DBAPIError

from benchmarks.api_check import RouteFailure, check
from benchmarks.compare_layouts import compare
from benchmarks.query_contracts import contracts_by_name
from benchmarks.scale_input import TIERS, freeze
from benchmarks.summary import compact
from etl.campaign import STATUS, exclusive, now, open_state, resources, save, settings
from etl.config import target
from etl.month_scope import MONTHS, PILOT, PILOT_SHA, PRIVATE, pinned
from etl.scale_preflight import ALLOWANCES, GIB


def stop_file(tier: int) -> Path:
    return PRIVATE / f"scale-{tier}-stop-v1.json"


def run(tier: int | None) -> dict:
    if tier is not None and stop_file(tier).exists():
        raise ValueError("tier has a durable stop; review resource plan before any new trial")
    if json.loads(STATUS.read_bytes())["status"] not in ("accepted", "stopped"):
        raise ValueError("campaign acceptance is required")
    with target() as mon, target() as c:
        settings(mon)
        settings(c)
        open_state(mon, pinned(PILOT, PILOT_SHA))
        before = resources(mon)
        with c.begin():
            c.exec_driver_sql("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ")
            # 1 GiB per process; one leader and at most two workers, below the
            # 4 GiB workfile allowance. Temp relation bytes are checked separately.
            if (
                c.exec_driver_sql(
                    "SELECT greatest(current_setting('max_parallel_workers_per_gather')::int, "
                    "current_setting('max_parallel_maintenance_workers')::int)"
                ).scalar_one()
                > 2
            ):
                raise ValueError("unexpected worker/workfile budget")
            frozen = freeze(c)
            indexes = (
                c.exec_driver_sql("""SELECT indexdef FROM pg_indexes WHERE schemaname='public'
                AND tablename IN ('service_requests','data_sources','agencies','categories')
                ORDER BY indexname""")
                .scalars()
                .all()
            )
            if any("candidate" in i for i in indexes):
                raise ValueError("unexpected public candidate index")
            peak = 0
            checked = time.monotonic()

            def guard() -> None:
                nonlocal peak, checked
                size = c.exec_driver_sql(
                    "SELECT coalesce(sum(pg_total_relation_size(oid)),0)::bigint FROM pg_class "
                    "WHERE relnamespace=pg_my_temp_schema() AND relkind='r'"
                ).scalar_one()
                peak = max(size, peak)

                def stop(reason: str, current: dict) -> None:
                    if tier is not None:
                        save(
                            stop_file(tier),
                            dict(
                                status="stopped_resource_gate",
                                tier=tier,
                                at=now(),
                                reason=reason,
                                population_digest=frozen.acceptance["population_digest"],
                                before=before,
                                sample=current,
                                observed_temp_relation_bytes=peak,
                            ),
                        )
                    raise ValueError(reason)

                if peak > ALLOWANCES["one_benchmark_tier"] * GIB:
                    stop("explicit benchmark relations exceed budget", {})
                if time.monotonic() - checked >= 60:
                    sample = resources(mon, enforce=False)
                    if not sample["passed"]:
                        stop("benchmark capacity gate failed", sample)
                    if (
                        sample["capacity"]["wsl_bytes"]["swap_free"]
                        < before["capacity"]["wsl_bytes"]["swap_free"]
                    ):
                        stop("benchmark swap pressure", sample)
                    checked = time.monotonic()

            if tier is None:
                try:
                    result = asyncio.run(check(frozen.acceptance, frozen=frozen))
                except RouteFailure as exc:
                    result = dict(status="failed", routes=exc.results)
            elif tier > frozen.eligible:
                result = dict(status="unavailable", tier=tier)
            else:
                q = contracts_by_name()["q5_radius_search"].parameters
                radius = (q["longitude"], q["latitude"], q["radius_metres"])
                try:
                    result = compact(
                        compare(
                            c,
                            [tier],
                            MONTHS[0],
                            frozen.acceptance["spec"]["end"],
                            "DCWP",
                            5,
                            radius,
                            "NYPD",
                            "cityquery-hash-v1",
                            frozen=frozen,
                            guard=guard,
                        )
                    )
                except DBAPIError as exc:
                    result = dict(
                        status="failed", tier=tier, sqlstate=getattr(exc.orig, "sqlstate", None)
                    )
        sources = sorted(Path("benchmarks").glob("*.py")) + [
            Path("benchmarks/candidate_indexes.sql")
        ]
        h = hashlib.sha256()
        for path in sources:
            h.update(path.name.encode() + b"\0" + path.read_bytes())
        return dict(
            result,
            evidence_version=1,
            at=now(),
            eligible=frozen.eligible,
            freeze=frozen.acceptance,
            code_sha256=h.hexdigest(),
            installed_indexes=indexes,
            resources_before=before,
            resources_after=resources(mon),
            sampled_peak_temp_relations_bytes=peak,
        )


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--tier", type=int, choices=TIERS)
    mode.add_argument("--api", action="store_true")
    args = parser.parse_args()
    with exclusive():
        result = run(args.tier)
        out = PRIVATE / f"{'api' if args.api else args.tier}-{time.time_ns()}-v1.json"
        save(out, result)
        print(out, result["status"])
        if result["status"] == "failed":
            raise SystemExit(1)


if __name__ == "__main__":
    main()
