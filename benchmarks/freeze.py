"""Compare nested tiers only after capture DQ and immutable population fingerprint parity."""

import argparse
import hashlib
import json
import subprocess
from datetime import UTC, datetime
from pathlib import Path

from backend.app.db.migration_target import docker
from benchmarks.compare_layouts import compare
from benchmarks.query_contracts import contracts_by_name
from benchmarks.summary import compact
from etl.config import target
from etl.fetch_nyc311 import MAX_ROWS, atomic
from etl.fingerprint import ordered_digest
from etl.run_dq import report


def main() -> None:
    a = argparse.ArgumentParser(description=__doc__)
    a.add_argument("--dir", required=True, type=Path)
    a.add_argument("--acceptance", required=True, type=Path)
    a.add_argument("--output", required=True, type=Path)
    a.add_argument("--tier", required=True, type=int, action="append")
    a.add_argument("--agency", required=True)
    a.add_argument("--broad-agency", required=True)
    a.add_argument(
        "--selection",
        choices=("external_request_id", "cityquery-hash-v1"),
        default="external_request_id",
    )
    a.add_argument(
        "--local-radius",
        action="store_true",
        help="Approved local WGS84 analysis only; fixed contract reference centre, 1 km",
    )
    args = a.parse_args()
    acceptance = json.loads(args.acceptance.read_text())
    with target() as c:
        dq = report(c, args.dir)
        if (
            dq["status"] != "passed"
            or acceptance["status"] != "passed"
            or not acceptance["replay_unchanged"]
            or dq["manifest_sha256"] != acceptance["manifest_sha256"]
        ):
            raise ValueError("capture has not passed acceptance")
        with c.begin():
            c.exec_driver_sql("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ")
            c.exec_driver_sql("SET LOCAL statement_timeout='60s'")
            c.exec_driver_sql("SET LOCAL temp_file_limit='512MB'")
            n = c.exec_driver_sql("SELECT count(*) FROM service_requests").scalar_one()
            if n > MAX_ROWS or not all(1 <= i <= n for i in args.tier):
                raise ValueError("outside approved comparison budget")
            if ordered_digest(c, "public.service_requests") != acceptance["population_digest"]:
                raise ValueError("accepted population changed")
            q5 = contracts_by_name()["q5_radius_search"].parameters
            radius = (
                (q5["longitude"], q5["latitude"], q5["radius_metres"])
                if args.local_radius
                else None
            )
            indexes = (
                c.exec_driver_sql(
                    "SELECT indexdef FROM pg_indexes WHERE schemaname='public' AND tablename IN "
                    "('data_sources','service_requests','agencies','categories') ORDER BY indexname"
                )
                .scalars()
                .all()
            )
            data = compact(
                compare(
                    c,
                    args.tier,
                    dq["spec"]["start"],
                    dq["spec"]["end"],
                    args.agency,
                    5,
                    radius,
                    args.broad_agency,
                    selection=args.selection,
                )
            )
    paths = sorted(Path("benchmarks").glob("*.py")) + [Path("benchmarks/candidate_indexes.sql")]
    h = hashlib.sha256()
    for p in paths:
        h.update(p.name.encode() + b"\0" + p.read_bytes())
    data.update(
        measured_at=datetime.now(UTC).isoformat(),
        engine=json.loads(
            docker("info", "--format", '{"cpus":{{.NCPU}},"memory_bytes":{{.MemTotal}}}')
        ),
        container_limits=json.loads(
            docker(
                "inspect",
                "--format",
                '{"nano_cpus":{{.HostConfig.NanoCpus}},"memory_bytes":{{.HostConfig.Memory}}}',
                docker("compose", "ps", "-q", "db"),
            )
        ),
        git_head=subprocess.check_output(["git", "rev-parse", "HEAD"], text=True).strip(),
        benchmark_code_sha256=h.hexdigest(),
        capture=dq["capture"],
        manifest_sha256=dq["manifest_sha256"],
        population_digest=acceptance["population_digest"],
        population=dq["population"],
        borough_counts=dq["borough_counts"],
        truncated=dq["truncated"],
        spec=dq["spec"],
        installed_indexes=indexes,
    )
    atomic(args.output, (json.dumps(data, default=str, indent=1) + "\n").encode())


if __name__ == "__main__":
    main()
