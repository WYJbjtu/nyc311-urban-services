"""Exact aggregates on one creation-time cohort. No query caching or raw location output."""

from datetime import datetime
from typing import Any, Literal

from fastapi import HTTPException
from sqlalchemy import Connection

from backend.app.schemas.geography import BY_REPORT, DISTRICTS
from backend.app.schemas.query import RegionWindow
from backend.app.services.cohorts import predicate

View = Literal[
    "problems",
    "agencies",
    "areas",
    "trends",
    "daily",
    "weekly",
    "cross-tabulation",
    "borough-cross",
]
# PostgreSQL weeks start on Monday; bucket the filtered source wall times, not UTC instants.
PERIODS = {"daily": "day", "weekly": "week", "trends": "month"}
STATS = """count(*) AS count, count(*) FILTER(WHERE status='Closed') AS closed,
 count(*) FILTER(WHERE status='Closed' AND closed_at>=created_at) AS eligible,
 count(*) FILTER(WHERE status='Closed' AND closed_at IS NULL) AS missing_close,
 count(*) FILTER(WHERE status='Closed' AND closed_at<created_at) AS negative,
 count(*) FILTER(WHERE status IS DISTINCT FROM 'Closed') AS other_status,
 count(*) FILTER(WHERE status='Closed' AND closed_at-created_at>interval '365 days') AS over_year,
 percentile_cont(.5) WITHIN GROUP (ORDER BY extract(epoch FROM (closed_at-created_at))/3600)
 FILTER(WHERE status='Closed' AND closed_at>=created_at) AS hours,
 100.0*count(*) FILTER(WHERE status='Closed')/nullif(count(*),0) AS closed_percent"""
CAT = "(SELECT category_label FROM categories c WHERE c.category_id=g.category_id)"
AGENCY = """coalesce((SELECT display_name FROM agencies a
    WHERE a.source_id=g.source_id AND a.agency_code=g.agency_code),g.reported_name)"""


def values(q: RegionWindow) -> dict:
    p = q.model_dump()
    if q.district is not None:
        p["community_board"] = DISTRICTS[q.district][1]
    return p


def bounded(c: Connection, sql: str, p: dict) -> list[dict]:
    rows = c.exec_driver_sql(sql + " LIMIT 4097", p).mappings().all()
    if len(rows) > 4096:
        raise HTTPException(503, "group_budget_exceeded")
    return [dict(row) for row in rows]


def groups(c: Connection, q: RegionWindow, view: View) -> list[dict]:
    p = values(q)
    by, label, secondary = {
        "problems": ("category_id", CAT, "NULL::text"),
        "agencies": ("source_id,agency_code", "agency_code", AGENCY),
        "areas": (
            ("community_board", "community_board", "NULL::text")
            if q.borough
            else ("administrative_area", "administrative_area", "NULL::text")
        ),
        **{
            k: (
                f"date_trunc('{unit}',created_at) AS bucket",
                "CAST(CAST(bucket AS date) AS text)",
                "NULL::text",
            )
            for k, unit in PERIODS.items()
        },
        "cross-tabulation": ("agency_code,category_id", "agency_code", CAT),
        "borough-cross": ("administrative_area,category_id", "administrative_area", CAT),
    }[view]
    keys = "1,2" if view in ("agencies", "cross-tabulation", "borough-cross") else "1"
    name = (
        ",CASE WHEN min(reported_agency_name)=max(reported_agency_name) "
        "THEN min(reported_agency_name) END AS reported_name"
        if view == "agencies"
        else ""
    )
    order = "1" if view in PERIODS else "3 DESC,1 NULLS LAST,2 NULLS LAST"
    rows = bounded(
        c,
        f"""WITH g AS (SELECT {by},count(*) AS count{name} FROM service_requests r
        WHERE {predicate(p)} GROUP BY {keys}) SELECT {label} AS label,{secondary} AS secondary,count
        FROM g ORDER BY {order}""",
        p,
    )
    if view == "areas" and q.borough:
        for row in rows:
            row["district"] = BY_REPORT.get((q.borough, row["label"]))
    return rows


def stats(c: Connection, q: RegionWindow) -> dict:
    p = values(q)
    return dict(
        c.exec_driver_sql(f"SELECT {STATS} FROM service_requests r WHERE {predicate(p)}", p)
        .mappings()
        .one()
    )


def closure(c: Connection, q: RegionWindow) -> list[dict]:
    p = values(q)
    return bounded(
        c,
        f"""WITH g AS (SELECT category_id,{STATS} FROM service_requests r
        WHERE {predicate(p)} GROUP BY category_id) SELECT {CAT} AS label,g.* FROM g
        ORDER BY hours DESC NULLS LAST,label NULLS LAST""",
        p,
    )


def regions(c: Connection, q: RegionWindow) -> dict:
    p = values(q)
    col = "community_board" if q.borough else "administrative_area"
    rows = bounded(
        c,
        f"""SELECT {col} AS label,grouping({col}) AS is_total,{STATS}
        FROM service_requests r WHERE {predicate(p)} GROUP BY GROUPING SETS (({col}),())
        ORDER BY count DESC,label NULLS LAST""",
        p,
    )
    for r in rows:
        r["district"] = BY_REPORT.get((q.borough, r["label"]))
    return dict(
        total=next(r for r in rows if r["is_total"]), items=[r for r in rows if not r["is_total"]]
    )


PILOT_MONTH = "2024-12-01"


def verified_coverage(
    c: Connection, meta: dict[str, Any], receipt: dict, *, counts: dict[str, int] | None = None
) -> dict:
    """Accept the reviewed immutable local edition only; never derive months from extent."""
    no = {"status": "unverified"}
    pop = receipt["months"][-1]["dq"]["population"]
    if meta["accepted_count"] != receipt["accepted_facts"] or any(
        meta[mk] != datetime.fromisoformat(pop[pk])
        for mk, pk in [
            ("min_created_at", "first_created"),
            ("max_created_at", "last_created"),
            ("latest_ingested_at", "last_accepted"),
            ("latest_observed_at", "last_observed"),
        ]
    ):
        return no
    if not c.exec_driver_sql("SELECT to_regclass('etl_v2.parts') IS NOT NULL").scalar_one():
        return no
    parts = dict(
        c.exec_driver_sql(
            "SELECT manifest_hash,sum(rows) FROM etl_v2.parts "
            "GROUP BY manifest_hash HAVING bool_and(accepted)"
        ).all()
    )
    if any(
        parts.get(m["manifest_sha256"]) != m["captured"]
        or not m["accepted_checkpoint"]
        or m["dq"]["status"] != "passed"
        for m in receipt["months"]
    ):
        return no
    if counts is None:
        counts = dict(
            c.exec_driver_sql(
                "SELECT to_char(date_trunc('month',created_at),'YYYY-MM-DD'),count(*) "
                "FROM service_requests GROUP BY date_trunc('month',created_at)"
            ).all()
        )
    expected = {m["month"]: m["captured"] for m in receipt["months"]}
    expected[PILOT_MONTH] = receipt["accepted_facts"] - receipt["accepted_in_target"]
    # Disjoint monthly filters must exhaust count(*), including any NULL or stray dates.
    if counts != expected or sum(counts.values()) != meta["accepted_count"]:
        return no
    return {
        "status": "verified",
        "version": receipt["months"][-1]["population_digest"],
        "complete_months": receipt["complete_months"],
        "partial_months": [PILOT_MONTH],
    }
