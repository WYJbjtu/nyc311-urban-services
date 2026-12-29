"""All small-area surfaces use the same fixed partition and suppression decision."""

import json
from datetime import date

from fastapi import HTTPException
from sqlalchemy import Connection

from backend.app.db.edition import research
from backend.app.schemas.neighborhood import AreaWindow
from backend.app.services.coverage import availability, dataset
from backend.app.services.spatial_version import BOUNDARY, DATASET, METHOD, SPECIAL

MINIMUM = 100
RENDER = (
    "ST_AsGeoJSON(ST_ReducePrecision(ST_Transform("
    "ST_SimplifyPreserveTopology(a.geom,15),4326),0.000001),6)::json"
)


def edition(c: Connection) -> list[date]:
    if research():
        # Reader pins the immutable verified file, including the spatial schema.
        meta = dataset(c)
        coverage = meta["coverage"]
        ready = c.exec_driver_sql(
            "SELECT count(*)=1 AND bool_and(boundary=%(boundary)s AND method=%(method)s "
            "AND assignments=%(count)s) FROM cq_spatial.edition",
            {"boundary": BOUNDARY, "method": METHOD, "count": meta["accepted_count"]},
        ).scalar_one()
        if not ready or coverage.get("status") != "verified":
            raise HTTPException(503, "spatial_edition_unavailable")
        return [date.fromisoformat(m) for m in coverage["complete_months"]]
    row = c.exec_driver_sql(
        """SELECT ready AND dataset=%s AND boundary=%s AND method=%s AND
        (SELECT count(*)=4 FROM pg_trigger WHERE tgname='cq_spatial_dirty'
         AND tgenabled IN ('O','A') AND
         tgrelid IN ('public.service_requests'::regclass,'public.categories'::regclass,
           'cq_spatial.area'::regclass,'cq_spatial.assignment'::regclass)) current,
         months FROM cq_spatial.edition WHERE singleton""",
        (DATASET, BOUNDARY, METHOD),
    ).one_or_none()
    if not row or not row.current:
        raise HTTPException(503, "spatial_edition_unavailable")
    return row.months


def release(counts: dict[str | None, int]) -> tuple[dict[str, int], dict]:
    total = sum(counts.values())
    shown = {code: n for code, n in counts.items() if code and code not in SPECIAL and n >= MINIMUM}
    hidden = [n for code, n in counts.items() if code not in shown]
    # Parent totals are already known. Never leave one withheld cell or a tiny residual.
    if shown and hidden and (len(hidden) == 1 or sum(hidden) < MINIMUM):
        del shown[min(shown, key=lambda k: (shown[k], k))]
    undecided = counts.get(None, 0)
    return shown, dict(
        district_total=total,
        published=sum(shown.values()),
        not_located=undecided
        if all(k is None or k in shown for k in counts) and (not undecided or undecided >= MINIMUM)
        else None,
    )


# Month is an indexed candidate bound ONLY. The same exact wall-time predicate
# defines membership for the partition and every statistic in the card.
COHORT = """FROM cq_spatial.assignment a JOIN public.service_requests r USING(request_id)
    WHERE a.district=%(district)s AND a.month >= %(first_month)s AND a.month < %(end)s
    AND r.created_at >= %(start)s AND r.created_at < %(end)s"""
COUNT_SQL = f"SELECT a.nta,count(*) {COHORT} GROUP BY a.nta"


def binds(q: AreaWindow) -> dict:
    return dict(
        district=q.district, first_month=q.start.date().replace(day=1), start=q.start, end=q.end
    )


def partition(c: Connection, q: AreaWindow) -> tuple[dict[str, int], dict]:
    # Longer city/district research queries do not widen the small-area disclosure policy.
    if (q.end - q.start).days > 366:
        raise HTTPException(422, "neighborhood_review_window_exceeded")
    state = availability(c, edition(c), q)
    counts = dict(c.exec_driver_sql(COUNT_SQL, binds(q)).all()) if state != "unavailable" else {}
    shown, coverage = release(counts)
    if not counts and state != "complete":
        coverage = dict.fromkeys(coverage)  # Unobserved is not zero.
    return shown, dict(coverage, availability=state)


def boundaries(c: Connection) -> dict:
    edition(c)
    if research():
        items = c.exec_driver_sql(
            "SELECT code,name,anchor,outline FROM cq_spatial.area "
            "WHERE kind='nta' AND outline IS NOT NULL ORDER BY name"
        ).mappings()
        return {
            "items": [
                dict(
                    code=r["code"],
                    name=r["name"],
                    anchor=r["anchor"],
                    geometry=json.loads(r["outline"]),
                )
                for r in items
                if r["code"] not in SPECIAL
            ]
        }
    # Public register, independent of occupancy, disclosure, and selected dates.
    rows = c.exec_driver_sql(
        f"""SELECT code,name,{RENDER} AS geometry,
      ST_AsGeoJSON(ST_Transform(ST_PointOnSurface(a.geom),4326),6)::json->'coordinates' anchor
      FROM cq_spatial.area a WHERE kind='nta' AND NOT(code=ANY(%s)) ORDER BY name""",
        (list(SPECIAL),),
    ).mappings()
    return dict(items=list(rows))


def areas(c: Connection, q: AreaWindow) -> dict:
    shown, coverage = partition(c, q)
    return dict(items=[dict(code=k, count=n) for k, n in sorted(shown.items())], coverage=coverage)


DETAIL_SQL = f"""WITH cohort AS MATERIALIZED (SELECT r.category_id,r.status,
          r.closed_at-r.created_at AS duration {COHORT} AND a.nta=%(code)s),
        ranks AS (SELECT category_id,count(*) n,rank() OVER (ORDER BY count(*) DESC) rank
          FROM cohort GROUP BY category_id),
        s AS (SELECT count(*) n,count(*) FILTER(WHERE status='Closed') closed,
         count(*) FILTER(WHERE status='Closed' AND duration>=interval '0 seconds') eligible,
         percentile_cont(0.5) WITHIN GROUP (ORDER BY extract(epoch FROM duration)/3600)
         FILTER(WHERE status='Closed' AND duration>=interval '0 seconds') AS hours FROM cohort)
        SELECT a.code,a.name,n AS count, CASE WHEN closed >= %(k)s AND n-closed >= %(k)s
          THEN 5*round(20.0*closed/n) END closed_percent_band,
         CASE WHEN eligible >= %(k)s THEN round(hours::numeric,1) END median_hours,
         (SELECT CASE WHEN count(*)=1 THEN max(category_label) END FROM ranks
          LEFT JOIN categories USING(category_id)
          WHERE rank=1 AND ranks.n>=%(k)s) leading_problem
        FROM s,cq_spatial.area a WHERE a.kind='nta' AND code=%(code)s"""


def detail(c: Connection, q: AreaWindow, code: str) -> dict:
    shown, coverage = partition(c, q)
    if coverage["availability"] == "unavailable":
        raise HTTPException(404, "no_verified_coverage")
    if code not in shown:
        raise HTTPException(404, "area_not_disclosed")
    row = dict(
        c.exec_driver_sql(
            # DuckDB's unqualified NUMERIC has only three fractional places.
            DETAIL_SQL.replace("hours::numeric", "hours") if research() else DETAIL_SQL,
            dict(**binds(q), code=code, k=MINIMUM),
        )
        .mappings()
        .one()
    )
    if row["count"] != shown[code]:
        raise HTTPException(503, "spatial_edition_unavailable")
    return dict(row, availability=coverage["availability"])


def context(c: Connection, q: AreaWindow) -> dict:
    edition(c)
    if research():
        outlines = (
            c.exec_driver_sql(
                "SELECT a.outline FROM cq_spatial.area a JOIN cq_spatial.context t "
                "ON a.kind='tract' AND a.code=t.tract WHERE t.district=%(district)s "
                "ORDER BY a.code LIMIT 257",
                {"district": q.district},
            )
            .scalars()
            .all()
        )
        if len(outlines) > 256:
            raise HTTPException(503, "group_budget_exceeded")
        return {"items": [json.loads(row) for row in outlines]}
    rows = (
        c.exec_driver_sql(
            f"""SELECT {RENDER} FROM cq_spatial.area a JOIN cq_spatial.area d
        ON d.kind='district' AND d.code=%s WHERE a.kind='tract' AND ST_Intersects(a.geom,d.geom)
        ORDER BY a.code LIMIT 257""",
            (str(q.district),),
        )
        .scalars()
        .all()
    )
    if len(rows) > 256:
        raise HTTPException(503, "group_budget_exceeded")
    return {"items": rows}
