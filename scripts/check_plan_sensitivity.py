"""Compare planner choices for fixed local board reads; session-only, no DDL/indexes."""

import json
from pathlib import Path

from sqlalchemy.exc import DBAPIError

from backend.app.db.reader import Reader, create_pool
from backend.app.services.cohorts import area_sql
from benchmarks.query_contracts import contracts_by_name
from benchmarks.summary import nodes


def main() -> None:
    e = create_pool()
    output = {}
    try:
        for category in (None, "Noise - Residential"):
            p = dict(start="2025-01-01", end="2025-11-01", borough="BRONX", category_label=category)
            for variant, sql in [
                ("original", contracts_by_name()["q4_borough_counts"].sql),
                ("scoped", area_sql(p)),
            ]:
                args = []
                for k in p:
                    token = f"%({k})s"
                    if token in sql:
                        args.append(k)
                        sql = sql.replace(token, f"${len(args)}")
                types = ",".join("timestamp" if k in ("start", "end") else "text" for k in args)
                literals = ",".join(repr(p[k]) if p[k] is not None else "NULL" for k in args)
                for mode in ("force_generic_plan", "force_custom_plan"):
                    with Reader(e).snapshot() as c:
                        c.exec_driver_sql(f"SET LOCAL plan_cache_mode={mode}")
                        c.exec_driver_sql(f"PREPARE m4q({types}) AS " + sql + " LIMIT 501")
                        cmd = f" EXECUTE m4q({literals})"
                        key = f"{variant}/{mode}/{category or 'all'}"
                        plan = c.exec_driver_sql("EXPLAIN (FORMAT JSON)" + cmd).scalar_one()[0]
                        result = {"estimate_nodes": nodes(plan["Plan"])}
                        output[key] = result
                        try:
                            with c.begin_nested():
                                ex = c.exec_driver_sql(
                                    "EXPLAIN (ANALYZE,BUFFERS,FORMAT JSON)" + cmd
                                ).scalar_one()[0]
                                result.update(
                                    server_ms=ex["Execution Time"], actual_nodes=nodes(ex["Plan"])
                                )
                        except DBAPIError as exc:
                            result["sqlstate"] = getattr(exc.orig, "sqlstate", None)
                        c.exec_driver_sql("DEALLOCATE m4q")
    finally:
        e.dispose()
    Path(".local/m4/plan-sensitivity.json").write_text(json.dumps(output, indent=2) + "\n")
    print([(k, v.get("server_ms", v.get("sqlstate"))) for k, v in output.items()])


if __name__ == "__main__":
    main()
