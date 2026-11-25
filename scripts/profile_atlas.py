"""Time actual application SELECTs on the verified edition. No per-request values exported."""

import json
from collections.abc import Callable
from pathlib import Path
from typing import Any

from sqlalchemy import Connection, event

from backend.app.db.reader import QueryTimeout, Reader, create_pool
from backend.app.schemas.query import Cohort, Search
from backend.app.services import atlas, queries
from benchmarks.summary import nodes, spread


def profile(reader: Reader, run: Callable[[Connection], Any]) -> dict:
    samples = []
    try:
        with reader.snapshot() as c:
            statements = []

            def remember(
                _c: Connection, _cur: Any, sql: str, p: dict, _ctx: Any, _many: bool
            ) -> None:
                statements.append((sql, p))

            event.listen(c, "before_cursor_execute", remember)
            try:
                run(c)  # One untimed real execution (including bound params).
            finally:
                event.remove(c, "before_cursor_execute", remember)
            assert len(statements) == 1
            sql, p = statements[0]
            assert sql.lstrip().startswith(("SELECT", "WITH"))
            for _ in range(3):
                plan = c.exec_driver_sql(
                    "EXPLAIN (ANALYZE,BUFFERS,FORMAT JSON) " + sql, p
                ).scalar_one()[0]
                samples.append((plan["Execution Time"], nodes(plan["Plan"])))
    except QueryTimeout:
        return {"failure": "query_timeout", "completed": len(samples)}
    return {
        "server_ms": spread([t for t, _ in samples]),
        "median_nodes": sorted(samples, key=lambda v: v[0])[1][1],
    }


def main() -> None:
    e = create_pool()
    r = Reader(e)
    out = {}
    try:
        with r.snapshot() as c:
            assert (
                c.exec_driver_sql("SELECT count(*) FROM service_requests").scalar_one() == 3022059
            )
        for name, kw in [
            ("october", dict(start="2025-10-01")),
            ("full-city", dict(start="2025-01-01")),
        ]:
            q = Cohort(**kw, end="2025-11-01")
            for f in [atlas.regions, atlas.stats, atlas.closure]:
                out[name + "/" + f.__name__] = profile(r, lambda c, f=f, q=q: f(c, q))
            if name == "october":
                for view in ("problems", "agencies", "areas", "trends", "cross-tabulation"):
                    out[name + "/" + view] = profile(
                        r, lambda c, v=view, q=q: atlas.groups(c, q, v)
                    )
        q = Search(
            start="2025-01-01",
            end="2025-11-01",
            borough="BRONX",
            district=201,
            category_label="Noise - Residential",
            status="Closed",
            agency_code="NYPD",
            channel="PHONE",
            limit=10,
        )
        out["combined-search"] = profile(r, lambda c: queries.search(c, q, (None, None)))
    finally:
        e.dispose()
        path = Path(".local/m4/atlas-plans.json")
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(out, indent=2) + "\n")
    for k, v in out.items():
        print(k, v.get("server_ms", v.get("failure")))
    if any("failure" in v for v in out.values()):
        raise SystemExit(1)


if __name__ == "__main__":
    main()
