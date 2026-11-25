"""All small-area surfaces use the same fixed partition and suppression decision."""

from fastapi import HTTPException
from sqlalchemy import Connection

from backend.app.schemas.neighborhood import AreaMonth
from backend.app.services.spatial_version import BOUNDARY, DATASET, METHOD, SPECIAL

MINIMUM = 100
RENDER = (
    "ST_AsGeoJSON(ST_ReducePrecision(ST_Transform("
    "ST_SimplifyPreserveTopology(a.geom,15),4326),0.000001),6)::json"
)


def edition(c: Connection, q: AreaMonth) -> None:
    row = c.exec_driver_sql(
        """SELECT ready AND dataset=%s AND boundary=%s AND method=%s AND
        (SELECT count(*)=4 FROM pg_trigger WHERE tgname='cq_spatial_dirty'
         AND tgenabled IN ('O','A') AND
         tgrelid IN ('public.service_requests'::regclass,'public.categories'::regclass,
           'cq_spatial.area'::regclass,'cq_spatial.assignment'::regclass)) current,
         %s::date=ANY(months) complete FROM cq_spatial.edition WHERE singleton""",
        (DATASET, BOUNDARY, METHOD, q.start),
    ).one_or_none()
    if not row or not row.current:
        raise HTTPException(503, "spatial_edition_unavailable")
    if not row.complete:
        raise HTTPException(422, "Complete verified month required")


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


def partition(c: Connection, q: AreaMonth) -> tuple[dict[str, int], dict]:
    edition(c, q)
    counts = dict(
        c.exec_driver_sql(
            "SELECT nta,count(*) FROM cq_spatial.assignment "
            "WHERE district=%s AND month=%s GROUP BY nta",
            (q.district, q.start.date()),
        ).all()
    )
    return release(counts)


def areas(c: Connection, q: AreaMonth) -> dict:
    shown, coverage = partition(c, q)
    rows = c.exec_driver_sql(
        f"""SELECT code,name,{RENDER} AS geometry,
      ST_AsGeoJSON(ST_Transform(ST_PointOnSurface(a.geom),4326),6)::json->'coordinates' anchor
      FROM cq_spatial.area a WHERE kind='nta' AND code=ANY(%s) ORDER BY name LIMIT 263""",
        (list(shown),),
    ).mappings()
    items = [dict(r, count=shown[r["code"]]) for r in rows]
    if len(items) != len(shown) or len(items) > 262:
        raise HTTPException(503, "spatial_edition_unavailable")
    return dict(items=items, coverage=coverage)


def detail(c: Connection, q: AreaMonth, code: str) -> dict:
    shown, _ = partition(c, q)
    if code not in shown:
        raise HTTPException(404, "Area not available")
    # Ranking counts/eligible denominators stay server-side. Never serialize individual rows.
    row = dict(
        c.exec_driver_sql(
            """WITH cohort AS MATERIALIZED (SELECT r.category_id,r.status,
          r.closed_at-r.created_at AS duration FROM cq_spatial.assignment a
          JOIN service_requests r USING(request_id)
          WHERE a.district=%(district)s AND a.month=%(month)s AND a.nta=%(code)s),
        ranks AS (SELECT category_id,count(*) n,rank() OVER (ORDER BY count(*) DESC) rank
          FROM cohort GROUP BY category_id),
        s AS (SELECT count(*) n,count(*) FILTER(WHERE status='Closed') closed,
         count(*) FILTER(WHERE status='Closed' AND duration>=interval '0') eligible,
         percentile_cont(0.5) WITHIN GROUP (ORDER BY extract(epoch FROM duration)/3600)
         FILTER(WHERE status='Closed' AND duration>=interval '0') hours FROM cohort)
        SELECT a.code,a.name,n AS count, CASE WHEN closed >= %(k)s AND n-closed >= %(k)s
          THEN 5*round(20.0*closed/n) END closed_percent_band,
         CASE WHEN eligible >= %(k)s THEN round(hours::numeric,1) END median_hours,
         (SELECT CASE WHEN count(*)=1 THEN max(category_label) END FROM ranks
          LEFT JOIN categories USING(category_id)
          WHERE rank=1 AND ranks.n>=%(k)s) leading_problem
        FROM s,cq_spatial.area a WHERE a.kind='nta' AND code=%(code)s""",
            dict(district=q.district, month=q.start.date(), code=code, k=MINIMUM),
        )
        .mappings()
        .one()
    )
    if row["count"] != shown[code]:
        raise HTTPException(503, "spatial_edition_unavailable")
    return row


def context(c: Connection, q: AreaMonth) -> dict:
    edition(c, q)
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
