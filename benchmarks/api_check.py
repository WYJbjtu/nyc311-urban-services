"""Time real API handlers through ASGI, validate bodies locally, export only aggregates."""

import argparse
import asyncio
import json
import time
from dataclasses import replace
from datetime import datetime
from pathlib import Path

import httpx

from backend.app.main import app
from benchmarks.freeze import FINGERPRINT
from benchmarks.parity import reference, verify
from benchmarks.query_contracts import QUERY_CONTRACTS
from benchmarks.summary import spread
from etl.config import target
from etl.fetch_nyc311 import MAX_ROWS, atomic


async def check(acceptance: dict) -> dict:
    results = {}
    spec = acceptance["spec"]
    window = {k: spec[k] for k in ("start", "end")}
    routes = {
        "q1": "requests",
        "q2": "analytics/agency-category",
        "q3": "analytics/closure-duration",
        "q4": "analytics/boroughs",
        "q6": "analytics/monthly-volume",
    }
    with target() as db, db.begin():
        db.exec_driver_sql("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ")
        n = db.exec_driver_sql("SELECT count(*) FROM service_requests").scalar_one()
        if (
            n > MAX_ROWS
            or db.exec_driver_sql(FINGERPRINT).scalar_one() != acceptance["population_digest"]
        ):
            raise ValueError("not the accepted bounded population")
        db.exec_driver_sql(
            "CREATE TEMP TABLE cohort ON COMMIT DROP AS SELECT * FROM public.service_requests"
        )
        async with (
            app.router.lifespan_context(app),
            httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app), base_url="http://project/api/v1/"
            ) as client,
        ):

            async def get(path: str, params: dict | None = None, label: str | None = None) -> dict:
                times = []
                for i in range(6):
                    t = time.perf_counter()
                    res = await client.get(path, params=params)
                    ms = (time.perf_counter() - t) * 1000
                    if res.status_code != 200:
                        raise RuntimeError(f"API failed: HTTP {res.status_code}")
                    if i:
                        times.append(ms)
                results[label or path] = {"http": 200, "client_ms": spread(times), "repetitions": 5}
                return res.json()

            ready = await get("ready")
            assert ready == dict(database="reachable", schema_state="available", dataset="loaded")
            data = await get("dataset")
            assert data["accepted_count"] == n and data["source_key"] == spec["source"]
            for key, field in [
                ("min_created_at", "first_created"),
                ("max_created_at", "last_created"),
                ("latest_ingested_at", "last_accepted"),
                ("latest_observed_at", "last_observed"),
            ]:
                assert datetime.fromisoformat(data[key]) == datetime.fromisoformat(
                    acceptance["population"][field]
                )
            for path, cols in [
                ("agencies", "agency_code,display_name"),
                ("categories", "category_label"),
            ]:
                body = await get(path)
                expected = (
                    db.exec_driver_sql(f"SELECT {cols} FROM {path} ORDER BY 1").mappings().all()
                )
                assert body["items"] == expected and body["next_after"] is None
            for q in QUERY_CONTRACTS:
                prefix = q.name[:2]
                if prefix == "q5":
                    continue
                args = {**q.parameters, **window}
                public = window.copy()
                if prefix == "q1":
                    args["agency_code"] = "DOT"
                    public.update(agency_code="DOT", limit=100)
                body = await get(routes[prefix], public)
                expected, _ = reference(db, replace(q, parameters=args))
                items = body["items"]
                cols = db.exec_driver_sql(q.sql, args).keys()
                actual = []
                for r in items:
                    row = []
                    for k in cols:
                        v = r[k]
                        if k == "request_id":
                            v = int(v)
                        elif k in ("created_at", "closed_at", "month") and v is not None:
                            v = datetime.fromisoformat(v)
                        row.append(v)
                    actual.append(tuple(row))
                verify(actual, expected[:500])
                results[routes[prefix]]["returned"] = len(items)
                if prefix == "q1":
                    rid = items[0]["request_id"]
                    detail = await get("requests/" + rid, label="requests/{id}")
                    assert all(detail[k] == v for k, v in items[0].items())
                    extra = db.exec_driver_sql(
                        "SELECT reported_agency_name,resolution_action_updated_at "
                        "FROM service_requests WHERE request_id=%s",
                        (int(rid),),
                    ).one()
                    assert (
                        detail["reported_agency_name"] == extra[0]
                        and (
                            datetime.fromisoformat(detail["resolution_action_updated_at"])
                            if detail["resolution_action_updated_at"]
                            else None
                        )
                        == extra[1]
                    )
                else:
                    assert body["truncated"] == (len(expected) > 500)
    return dict(
        status="passed",
        population_digest=acceptance["population_digest"],
        transport="local ASGI in-process; real pool and DB, one warmup; excludes network",
        routes=results,
    )


def main() -> None:
    a = argparse.ArgumentParser(description=__doc__)
    a.add_argument("--acceptance", type=Path, required=True)
    a.add_argument("--output", type=Path, required=True)
    args = a.parse_args()
    r = asyncio.run(check(json.loads(args.acceptance.read_text())))
    atomic(args.output, (json.dumps(r, indent=2) + "\n").encode())


if __name__ == "__main__":
    main()
