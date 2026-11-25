"""Time real API handlers through ASGI, validate bodies locally, export only aggregates."""

import argparse
import asyncio
import json
import time
from dataclasses import replace
from datetime import datetime, timedelta
from pathlib import Path

import httpx
from sqlalchemy import event
from sqlalchemy.engine import ExceptionContext

from backend.app.main import app
from benchmarks.parity import reference, verify
from benchmarks.query_contracts import QUERY_CONTRACTS, QueryContract, contracts_by_name
from benchmarks.scale_input import Freeze
from benchmarks.summary import spread
from etl.config import target
from etl.fetch_nyc311 import MAX_ROWS, atomic
from etl.fingerprint import ordered_digest

# Wire column order, independent of the contract SELECT used by the HTTP handler.
FIELDS = {
    "q1": "request_id external_request_id agency_code category_label status created_at closed_at "
    "administrative_area submission_channel agency_display_name",
    "q2": "agency_code category_label request_count",
    "q3": "category_label all_requests closed_requests closed_missing_date "
    "closed_negative_duration other_or_missing_status closed_over_365_days "
    "eligible_requests median_close_hours",
    "q4": "administrative_area reported_board request_count",
    "q6": "month request_count",
}


class RouteFailure(RuntimeError):
    def __init__(self, results: dict) -> None:
        self.results = results
        super().__init__("HTTP verification failed")


async def check(acceptance: dict, *, frozen: Freeze | None = None) -> dict:
    if not __debug__:
        raise RuntimeError("verification requires enabled assertions")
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
        if frozen is not None:
            if acceptance != frozen.acceptance:
                raise ValueError("not the admitted scale evidence")
            db.exec_driver_sql("SET LOCAL temp_file_limit='1GB'")
            db.exec_driver_sql("SET LOCAL statement_timeout='180s'")  # SQL oracle, NOT API
        n = db.exec_driver_sql("SELECT count(*) FROM service_requests").scalar_one()
        if (frozen is None and n > MAX_ROWS) or ordered_digest(
            db, "public.service_requests"
        ) != acceptance["population_digest"]:
            raise ValueError("not the accepted bounded population")
        db.exec_driver_sql("CREATE TEMP VIEW cohort AS SELECT * FROM public.service_requests")
        async with (
            app.router.lifespan_context(app),
            httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app), base_url="http://project/api/v1/"
            ) as client,
        ):
            failures: list[str] = []

            @event.listens_for(app.state.reader.engine, "handle_error")
            def error_code(ctx: ExceptionContext) -> None:
                code = getattr(ctx.original_exception, "sqlstate", None)
                failures.append("query_canceled" if code == "57014" else "database_error")

            async def get(path: str, params: dict | None = None, label: str | None = None) -> dict:
                failures.clear()
                times = []
                for i in range(6):
                    t = time.perf_counter()
                    res = await client.get(path, params=params)
                    ms = (time.perf_counter() - t) * 1000
                    if res.status_code != 200:
                        results[label or path] = {
                            "http": res.status_code,
                            "attempt": i + 1,
                            "failed_client_ms": ms,
                            "completed_trials": len(times),
                            "db_errors": failures.copy(),
                        }
                        raise RouteFailure(results)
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
                after = None
                key = cols.split(",")[0]
                for page in range(100):
                    label = path if not page else f"{path}/page-{page + 1}"
                    body = await get(path, {"after": after} if after else {}, label)
                    expected = (
                        db.exec_driver_sql(
                            f"SELECT {cols} FROM {path} WHERE %(after)s::text IS NULL "
                            f"OR {key}>%(after)s ORDER BY 1 LIMIT 101",
                            {"after": after},
                        )
                        .mappings()
                        .all()
                    )
                    assert body["items"] == expected[:100]
                    after = expected[99][key] if len(expected) > 100 else None
                    assert body["next_after"] == after
                    if after is None:
                        break
                else:
                    raise ValueError("dictionary too large for verification budget")

            async def compare_page(
                q: QueryContract, public: dict, args: dict, label: str
            ) -> dict | None:
                prefix = q.name[:2]
                try:
                    body = await get(routes[prefix], public, label)
                except RouteFailure:
                    if frozen is not None:
                        return None  # preserve a failed case; test the independent routes too
                    raise
                reference_args = {**args, "limit": args["limit"] + 1} if prefix == "q1" else args
                expected, matched = reference(db, replace(q, parameters=reference_args))
                if prefix == "q1":
                    assert bool(body["next_cursor"]) == (len(expected) > args["limit"])
                    expected = expected[: args["limit"]]
                items = body["items"]
                cols = FIELDS[prefix].split()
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
                if prefix == "q6":
                    start, end = (datetime.fromisoformat(args[k]) for k in ("start", "end"))
                    for item, (month, _) in zip(items, actual, strict=True):
                        assert item["partial_window"] == (
                            month < start or (month.year, month.month) == (end.year, end.month)
                        )
                results[label].update(returned=len(items), matched=matched)
                if prefix != "q1":
                    assert body["truncated"] == (len(expected) > 500)
                return body

            for q in QUERY_CONTRACTS:
                prefix = q.name[:2]
                if prefix == "q5":
                    continue
                public = window.copy()
                if prefix == "q1":
                    public.update(agency_code="DOT", limit=100)
                args = {**q.parameters, **public}
                body = await compare_page(q, public, args, routes[prefix])
                if prefix == "q1" and body is not None:
                    items = body["items"]
                    if body["next_cursor"]:
                        anchor = items[-1]
                        await compare_page(
                            q,
                            {**public, "cursor": body["next_cursor"]},
                            {
                                **args,
                                "last_time": datetime.fromisoformat(anchor["created_at"]),
                                "last_id": int(anchor["request_id"]),
                            },
                            "requests/page-2",
                        )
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
            # Rank within this acceptance window, not the global category dictionary.
            selected = db.exec_driver_sql(
                """WITH counts AS (
                SELECT category_label,count(*) AS n FROM pg_temp.cohort JOIN categories
                USING(category_id) WHERE created_at>=%(start)s AND created_at<%(end)s GROUP BY 1)
                SELECT (SELECT category_label FROM counts ORDER BY n DESC,category_label LIMIT 1),
                       (SELECT category_label FROM counts ORDER BY n,category_label LIMIT 1)""",
                window,
            ).one()
            short_end = min(
                datetime.fromisoformat(window["start"]) + timedelta(hours=1),
                datetime.fromisoformat(window["end"]),
            ).isoformat()
            by_name = contracts_by_name()
            for label, name, filters in [
                ("borough/boards", "q4_borough_counts", {"borough": "BRONX"}),
                *(
                    [("borough/queens", "q4_borough_counts", {"borough": "QUEENS"})]
                    if frozen
                    else []
                ),
                ("trends/popular", "q6_monthly_volume", {"category_label": selected[0]}),
                ("trends/uncommon", "q6_monthly_volume", {"category_label": selected[1]}),
                ("closure/short-window", "q3_median_close_time", {"end": short_end}),
            ]:
                q = by_name[name]
                params = {**window, **filters}
                await compare_page(q, params, {**q.parameters, **params}, label)
    return dict(
        status="passed" if all(v["http"] == 200 for v in results.values()) else "failed",
        population_digest=acceptance["population_digest"],
        accepted_population=n,
        creation_window=window,
        truncated_capture=acceptance["truncated"],
        transport="local ASGI in-process; real pool and DB, one warmup; excludes network",
        routes=results,
    )


def main() -> None:
    a = argparse.ArgumentParser(description=__doc__)
    a.add_argument("--acceptance", type=Path, required=True)
    a.add_argument("--output", type=Path, required=True)
    args = a.parse_args()
    try:
        r = asyncio.run(check(json.loads(args.acceptance.read_text())))
    except RouteFailure as exc:
        r = {"status": "failed", "routes": exc.results}
    atomic(args.output, (json.dumps(r, indent=2) + "\n").encode())
    if r["status"] != "passed":
        raise SystemExit(1)


if __name__ == "__main__":
    main()
