"""Local, read-only M4 q4 parity and EXPLAIN comparison. No SQL predicates in evidence."""

import json
import statistics
import time
from datetime import UTC, datetime
from pathlib import Path

from backend.app.db.reader import Reader, create_pool
from backend.app.services.cohorts import area_sql
from benchmarks.query_contracts import contracts_by_name
from benchmarks.summary import nodes


def main() -> None:
    engine = create_pool()
    old = contracts_by_name()["q4_borough_counts"]
    cases = {}
    try:
        for borough, start, cat in [
            ("BRONX", "2025-01-01", None),
            ("BRONX", "2025-10-01", None),
            ("QUEENS", "2025-01-01", None),
            ("BRONX", "2025-10-01", "Noise - Residential"),
        ]:
            p = {
                **old.parameters,
                "start": start,
                "end": "2025-11-01",
                "borough": borough,
                "category_label": cat,
            }
            with Reader(engine).snapshot() as c:
                sqls = [q + " LIMIT 501" for q in (old.sql, area_sql(p))]
                rows = [c.exec_driver_sql(q, p).all() for q in sqls]
                assert rows[0] == rows[1]
                case = {
                    "matches": sum(r[-1] for r in rows[0]),
                    "groups": len(rows[0]),
                    "parity": True,
                }
                for key, sql in zip(("contract", "application"), sqls, strict=True):
                    samples = []
                    for _ in range(3):
                        t = time.perf_counter()
                        ex = c.exec_driver_sql(
                            "EXPLAIN (ANALYZE,BUFFERS,FORMAT JSON) " + sql, p
                        ).scalar_one()[0]
                        samples.append(ex["Execution Time"])
                    case[key] = {
                        "server_ms": {
                            "min": min(samples),
                            "median": statistics.median(samples),
                            "max": max(samples),
                        },
                        "last_explain_client_ms": (time.perf_counter() - t) * 1000,
                        "nodes": nodes(ex["Plan"]),
                    }
            cases[f"{borough}/{start}/{cat or 'all'}"] = case
    finally:
        engine.dispose()
    p = Path(".local/m4/board-plans.json")
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(
        json.dumps(
            {"at": datetime.now(UTC).isoformat(), "timeout_ms": 5000, "cases": cases}, indent=2
        )
        + "\n"
    )


if __name__ == "__main__":
    main()
