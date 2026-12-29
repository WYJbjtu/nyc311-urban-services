"""Finite, read-only research run. No mutation or replay of the academic benchmarks."""

import statistics
import time
from collections.abc import Callable

from backend.app.ai.semantic import Query, aggregate, verify
from backend.app.db.edition import accepted, research
from backend.app.db.reader import Reader, create_pool
from backend.app.schemas.query import Cohort, Search
from backend.app.services import atlas, queries
from etl.fetch_nyc311 import atomic, canonical
from scripts.capture311 import now


def measure() -> None:
    if not research():
        raise SystemExit("Research profile required")
    image, meta = accepted()
    start = time.monotonic()
    engine = create_pool()
    report = dict(
        edition=meta["edition"],
        started=now(),
        queries=[],
        hash_and_pool_ms=round(1000 * (time.monotonic() - start), 3),
    )
    plans = {}

    def case(label: str, fn: Callable) -> None:
        warm = fn()
        times = []
        for _ in range(5):
            then = time.perf_counter()
            out = fn()
            times.append(round(1000 * (time.perf_counter() - then), 3))
            if out != warm:
                raise ValueError("Result changed between identical reads")
        item = dict(label=label, runs=len(times), ms=times, median_ms=statistics.median(times))
        report["queries"].append(item)
        print(item, flush=True)

    try:
        with Reader(engine).snapshot() as c:
            case("Verify edition & vocabulary", lambda: verify(c))
            for name, end in [
                ("January", "2025-02-01"),
                ("Six months", "2025-07-01"),
                ("Full year", "2026-01-01"),
                ("23 months", "2026-12-01"),
            ]:
                q = Cohort(start="2025-01-01", end=end)
                case(name + " · by problem", lambda q=q: atlas.groups(c, q, "problems"))
                plans[name] = c.exec_driver_sql(
                    """EXPLAIN ANALYZE SELECT category_id,count(*) FROM
                 service_requests WHERE created_at >= %s AND created_at < %s GROUP BY 1""",
                    (q.start, q.end),
                ).one()[1]
            search = Search(start="2025-01-01", end="2026-12-01", borough="BRONX", limit=25)
            case("Bronx · 25 results", lambda: queries.search(c, search, (None, None)))
            case("Five boroughs · closure medians", lambda: atlas.regions(c, q))
            case(
                "Heating · matched comparison",
                lambda: aggregate(
                    c,
                    Query(
                        categories=["HEAT/HOT WATER", "Heat/Hot Water"],
                        group_by=["borough"],
                        start="2026-01-01",
                        end_inclusive="2026-11-30",
                        baseline={"start": "2025-01-01", "end_inclusive": "2025-11-30"},
                    ),
                    "E1",
                ),
            )
            sql = """SELECT nta,count(*) FROM service_requests JOIN cq_spatial.assignment
                  USING(request_id) WHERE district=109 AND created_at>=timestamp '2025-01-01'
                  AND created_at<timestamp '2026-12-01' GROUP BY 1 ORDER BY 1"""
            case("District · assignment join", lambda: c.exec_driver_sql(sql).all())
            plans["spatial"] = c.exec_driver_sql("EXPLAIN ANALYZE " + sql).one()[1]
            plans["lookup"] = (
                c.exec_driver_sql("""EXPLAIN ANALYZE SELECT status FROM service_requests
                WHERE request_id=(SELECT max(request_id) FROM service_requests)""").one()[1]
            )
        report["finished"] = now()
        atomic(image.parent / "plans.json", canonical(plans))
        atomic(image.parent / "measurements.json", canonical(report))
    finally:
        engine.dispose()


if __name__ == "__main__":
    measure()
