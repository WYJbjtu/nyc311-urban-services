"""Serial, aggregate-only local review benchmark. Never change indexes or timeouts."""

import json
import statistics
from math import ceil
from time import perf_counter

import httpx

from backend.app.db.migration_target import ROOT
from backend.app.db.reader import Reader, create_pool
from backend.app.schemas.neighborhood import AreaWindow
from backend.app.services.neighborhood import COUNT_SQL, DETAIL_SQL, MINIMUM, binds, edition

OUT = ROOT / ".local/neighborhood/date-plans.json"
TRIALS = 20


def latency(samples: list[float]) -> list[float]:
    return [
        round(statistics.median(samples), 2),
        round(sorted(samples)[ceil(0.95 * len(samples)) - 1], 2),
    ]


def run() -> None:
    results = []
    pool = create_pool()
    try:
        with (
            Reader(pool).snapshot() as c,
            httpx.Client(
                base_url="http://127.0.0.1:18732/api/v1/", trust_env=False, timeout=10
            ) as client,
        ):
            assert c.exec_driver_sql("SHOW statement_timeout").scalar_one() == "5s"
            assert client.get("spatial-mode").json() == {"local_review": True}
            edition(c)
            for start, end in [
                ("2025-10-15", "2025-10-16"),
                ("2025-10-10", "2025-10-17"),
                ("2025-10-02", "2025-11-01"),
                ("2025-08-03", "2025-11-01"),
                ("2025-01-01", "2025-11-01"),
            ]:
                params = dict(start=start, end=end, borough="MANHATTAN", district=112)
                markers = (
                    client.get("neighborhood/areas", params=params)
                    .raise_for_status()
                    .json()["items"]
                )
                code = max(markers, key=lambda m: m["count"])["code"]
                b = dict(**binds(AreaWindow(**params)), code=code, k=MINIMUM)
                result = {"params": params, "code": code}
                for name, path, queries in [
                    ("map", "areas", [COUNT_SQL]),
                    ("card", f"areas/{code}", [COUNT_SQL, DETAIL_SQL]),
                ]:
                    timings, server = [], []
                    for i in range(TRIALS + 1):
                        t = perf_counter()
                        r = client.get("neighborhood/" + path, params=params).raise_for_status()
                        elapsed = (perf_counter() - t) * 1000
                        if i:
                            timings.append(elapsed)
                    for i in range(TRIALS + 1):
                        plans = [
                            c.exec_driver_sql(
                                "EXPLAIN (ANALYZE, BUFFERS, FORMAT JSON) " + query, b
                            ).scalar_one()[0]
                            for query in queries
                        ]
                        if i:
                            server.append(sum(p["Execution Time"] for p in plans))
                    summary = dict(
                        http_ms=latency(timings), db_ms=latency(server), bytes=len(r.content)
                    )
                    print(start, name, summary, flush=True)
                    result[name] = dict(**summary, plans=plans)
                results.append(result)
    finally:
        pool.dispose()
    OUT.write_text(json.dumps(dict(trials=TRIALS, results=results), indent=2) + "\n")


if __name__ == "__main__":
    run()
