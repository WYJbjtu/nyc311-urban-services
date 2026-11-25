"""Investigate the 2025 q4 timeout, checking each successful HTTP response, not just the last."""

import asyncio
import time

import httpx
from sqlalchemy import event
from sqlalchemy.engine import ExceptionContext

from backend.app.main import app
from benchmarks.scale_input import freeze
from etl.campaign import exclusive, now, resources, save, settings
from etl.config import target
from etl.month_scope import PRIVATE


async def diagnostic() -> dict:
    with target() as c:
        settings(c)
        resources(c)
        with c.begin():
            c.exec_driver_sql("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
            frozen = freeze(c)
            window = {k: frozen.acceptance["spec"][k] for k in ("start", "end")}
            cases = {}
            async with (
                app.router.lifespan_context(app),
                httpx.AsyncClient(
                    transport=httpx.ASGITransport(app=app), base_url="http://project/api/v1/"
                ) as client,
            ):
                states = []

                @event.listens_for(app.state.reader.engine, "handle_error")
                def error(ctx: ExceptionContext) -> None:
                    states.append(getattr(ctx.original_exception, "sqlstate", None))

                for label, area in [("citywide", None), ("Bronx", "BRONX"), ("Queens", "QUEENS")]:
                    # Simple fact-only SQL with separate predicates for each grain.
                    group = "community_board" if area else "NULL::text"
                    filt = "AND administrative_area=%(area)s" if area else ""
                    expected = (
                        c.exec_driver_sql(
                            f"""SELECT administrative_area,{group} AS reported_board,
                        count(*) AS request_count FROM public.service_requests
                        WHERE created_at>=%(start)s AND created_at<%(end)s {filt}
                        GROUP BY 1,2 ORDER BY 3 DESC,1 NULLS LAST,2 NULLS LAST""",
                            {**window, "area": area},
                        )
                        .mappings()
                        .all()
                    )
                    params = {**window, **({"borough": area} if area else {})}
                    trials = []
                    for _ in range(6):
                        states.clear()
                        start = time.perf_counter()
                        resp = await client.get("analytics/boroughs", params=params)
                        trial = dict(
                            http=resp.status_code, client_ms=(time.perf_counter() - start) * 1000
                        )
                        trials.append(trial)
                        if resp.status_code != 200:
                            trial["sqlstates"] = states.copy()
                            break
                        body = resp.json()
                        if body["items"] != expected[:500] or body["truncated"] != (
                            len(expected) > 500
                        ):
                            raise RuntimeError("independent board groups differ")
                        trial["parity"] = "passed"
                    cases[label] = dict(
                        expected_groups=len(expected),
                        matches=sum(row["request_count"] for row in expected),
                        trials=trials,
                    )
    return dict(
        at=now(),
        evidence_version=1,
        population_digest=frozen.acceptance["population_digest"],
        window=window,
        api_statement_timeout_ms=5000,
        transport="fresh ASGI session and pool; first call per case warmup",
        cases=cases,
    )


if __name__ == "__main__":
    with exclusive():
        out = PRIVATE / f"board-check-{time.time_ns()}-v1.json"
        save(out, asyncio.run(diagnostic()))
        print(out)
