"""Serial full-population API checks against independent SQL. Save only aggregate evidence."""

import json
import math
import statistics
import time
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import httpx
from sqlalchemy import Connection

from backend.app.db.reader import Reader, create_pool


def independent(c: Connection, p: dict) -> tuple[str, dict]:
    bind = dict(p)
    if "district" in p:
        bind["board"] = f"{int(p['district']) % 100:02} {p['borough']}"
    terms = ["created_at >= %(start)s", "created_at < %(end)s"]
    for key, col in [
        ("category_label", "c.category_label"),
        ("borough", "administrative_area"),
        ("board", "community_board"),
        ("status", "status"),
        ("channel", "submission_channel"),
        ("agency_code", "r.agency_code"),
    ]:
        if key in bind:
            terms.append(f"{col}=%({key})s")
    return (
        " FROM service_requests r LEFT JOIN categories c USING(category_id) WHERE "
        + " AND ".join(terms)
    ), bind


def reference(c: Connection, p: dict, key: str) -> dict:
    base, b = independent(c, p)
    dims = {
        "problems": "category_label",
        "agencies": "agency_code",
        "areas": "community_board" if p.get("borough") else "administrative_area",
        "trends": "to_char(created_at,'YYYY-MM-01')",
        "cross-tabulation": "agency_code,category_label",
    }
    n = 2 if key == "cross-tabulation" else 1
    return {
        tuple(r[:-1]): r[-1]
        for r in c.exec_driver_sql(
            "SELECT "
            + dims[key]
            + ",count(*)"
            + base
            + " GROUP BY "
            + ",".join(map(str, range(1, n + 1))),
            b,
        )
    }


def durations(c: Connection, p: dict, group: str | None) -> dict:
    base, b = independent(c, p)
    sql = (
        """SELECT """
        + (group or "NULL::text")
        + """,count(*),count(*) FILTER(WHERE status='Closed'),
        count(closed_at) FILTER(WHERE status='Closed' AND created_at<=closed_at),
        count(*) FILTER(WHERE status='Closed' AND closed_at IS NULL),
        count(*) FILTER(WHERE status='Closed' AND created_at>closed_at),
        percentile_cont(0.5) WITHIN GROUP(ORDER BY extract(epoch FROM closed_at-created_at))
        FILTER(WHERE status='Closed' AND closed_at>=created_at)/3600.0,
        count(*) FILTER(WHERE status='Closed' AND closed_at>created_at+interval '365 days')"""
        + base
    )
    return {
        r[0]: tuple(r[1:]) for r in c.exec_driver_sql(sql + (" GROUP BY 1" if group else ""), b)
    }


def stats_equal(row: dict, ref: tuple) -> bool:
    keys = ("count", "closed", "eligible", "missing_close", "negative")
    return (
        tuple(row[k] for k in keys) == ref[:5]
        and (
            row["hours"] == ref[5]
            or (
                row["hours"] is not None
                and ref[5] is not None
                and math.isclose(row["hours"], ref[5], abs_tol=1e-8)
            )
        )
        and row["over_year"] == ref[6]
        and (
            math.isclose(row["closed_percent"], 100 * ref[1] / ref[0])
            if ref[0]
            else row["closed_percent"] is None
        )
        and row["other_status"] == row["count"] - row["closed"]
    )


def main() -> None:
    if not __debug__:
        raise RuntimeError("enabled assertions required")
    out = Path(".local/m4/application-check.json")
    out.parent.mkdir(parents=True, exist_ok=True)
    results = {}
    engine = create_pool()
    try:
        with (
            httpx.Client(
                base_url="http://127.0.0.1:8000/api/v1/", timeout=25, trust_env=False
            ) as client,
            Reader(engine).snapshot() as c,
        ):

            def timed(label: str, route: str, p: dict | None = None) -> Any:
                obs = []
                errors = []
                body = None
                for i in range(4):
                    t = time.perf_counter()
                    r = client.get(route, params=p)
                    ms = (time.perf_counter() - t) * 1000
                    if r.status_code != 200:
                        errors.append(
                            dict(
                                http=r.status_code,
                                ms=ms,
                                reason=r.json().get("detail")
                                if r.status_code == 503
                                else "request_error",
                            )
                        )
                        break
                    if i:
                        obs.append(ms)
                    body = r.json()
                results[label] = {
                    "repetitions": len(obs),
                    "failures": errors,
                    "client_ms": {
                        "min": min(obs),
                        "median": statistics.median(obs),
                        "max": max(obs),
                    }
                    if obs
                    else None,
                }
                return body if not errors else None

            meta = timed("dataset", "dataset")
            assert meta["coverage"]["status"] == "verified" and meta["accepted_count"] == 3022059
            opts = timed("options", "atlas/options")
            assert set(opts["statuses"]) == set(
                c.exec_driver_sql(
                    "SELECT DISTINCT status FROM service_requests WHERE status IS NOT NULL"
                ).scalars()
            )
            full = {"start": "2025-01-01", "end": "2025-11-01"}
            rare = c.exec_driver_sql(
                "SELECT category_label FROM service_requests JOIN categories USING(category_id) "
                "WHERE created_at>='2025-01-01' GROUP BY 1 ORDER BY count(*),1 LIMIT 1"
            ).scalar_one()
            for name, p in [
                ("october", {**full, "start": "2025-10-01"}),
                ("bronx-ten-months", {**full, "borough": "BRONX"}),
                (
                    "district-popular",
                    {
                        **full,
                        "borough": "BRONX",
                        "district": "201",
                        "category_label": "Noise - Residential",
                    },
                ),
                ("queens-rare", {**full, "borough": "QUEENS", "category_label": rare}),
            ]:

                def case(route: str, params: dict = p, label: str = name) -> Any:
                    return timed(label + "/" + route, route, params)

                def compare(view: str, rows: list, p: dict) -> None:
                    assert {
                        (r["label"], r["secondary"])
                        if view == "cross-tabulation"
                        else (r["label"],): r["count"]
                        for r in rows
                    } == reference(c, p, view)

                facet = {k: v for k, v in p.items() if k != "category_label"}
                r = case("atlas/facets", facet)
                if r:
                    compare("problems", r["items"], facet)
                s = case("atlas/summary")
                overall = durations(c, p, None)[None]
                if s:
                    assert stats_equal(s, overall)
                for view in ["problems", "agencies", "areas", "trends", "cross-tabulation"]:
                    r = case("atlas/groups/" + view)
                    if r:
                        compare(view, r["items"], p)
                r = case("atlas/closure")
                if r:
                    expected = durations(c, p, "category_label")
                    assert len(expected) == len(r["items"]) and all(
                        stats_equal(row, expected[row["label"]]) for row in r["items"]
                    )
                r = case("atlas/regions")
                if r:
                    expected = durations(
                        c, p, "community_board" if "borough" in p else "administrative_area"
                    )
                    assert (
                        stats_equal(r["total"], overall)
                        and len(expected) == len(r["items"])
                        and all(stats_equal(row, expected[row["label"]]) for row in r["items"])
                    )
                r = case("atlas/profile")
                if r:
                    for view, rows in r.items():
                        compare(view, rows, p)
            for route in ["atlas/regions", "atlas/summary", "atlas/closure"]:
                timed("full-city/" + route, route, full)
            p = {
                **full,
                "borough": "BRONX",
                "district": "201",
                "category_label": "Noise - Residential",
                "agency_code": "NYPD",
                "channel": "PHONE",
                "status": "Closed",
                "limit": "10",
            }
            facets = {k: v for k, v in p.items() if k not in ("limit", "category_label")}
            result = timed("combined facet", "atlas/facets", facets)
            if result:
                compare("problems", result["items"], facets)
            r = timed("combined search", "requests", p)
            r2 = timed("continuation", "requests", {**p, "cursor": r["next_cursor"]})
            base, bind = independent(c, p)
            expected = list(
                c.exec_driver_sql(
                    "SELECT request_id"
                    + base
                    + " ORDER BY created_at DESC,request_id DESC LIMIT 20",
                    bind,
                ).scalars()
            )
            assert [int(x["request_id"]) for x in r["items"] + r2["items"]] == expected
            detail = timed("detail", "requests/" + str(expected[0]))
            assert (
                detail["district"] == 201
                and detail["status"] == "Closed"
                and not {
                    "position",
                    "postal_code",
                    "address",
                    "distance_metres",
                    "longitude",
                    "latitude",
                }
                & detail.keys()
            )
            assert (
                client.get(
                    "requests", params={**p, "district": 202, "cursor": r["next_cursor"]}
                ).status_code
                == 422
            )
            assert client.get("requests", params={**p, "district": 301}).status_code == 422
    finally:
        engine.dispose()
        out.write_text(
            json.dumps(
                dict(
                    at=datetime.now(UTC).isoformat(),
                    transport="loopback HTTP; one warmup then three reads; serial",
                    full_city_note="full-city wide aggregates are latency-only probes",
                    cases=results,
                ),
                indent=2,
            )
            + "\n"
        )
    print(
        "Checked",
        len(results),
        "cases;",
        sum(len(r["failures"]) for r in results.values()),
        "failed calls",
    )
    if any(r["failures"] for r in results.values()):
        raise SystemExit(1)


if __name__ == "__main__":
    main()
