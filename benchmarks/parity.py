"""Independent SQL oracle. Transfer only output groups or one search page, never the cohort."""

from math import isclose

from sqlalchemy import Connection

from benchmarks.query_contracts import QueryContract

# A fail-closed reporting budget, not an output truncation rule. A contract returning
# more groups needs a streaming result comparator, not a silently shortened reference.
MAX_GROUPS = 10_000


def bounded_rows(c: Connection, sql: str, parameters: dict) -> list[tuple]:
    with c.exec_driver_sql(sql, parameters, execution_options={"yield_per": 512}) as result:
        rows = [tuple(r) for r in result.fetchmany(MAX_GROUPS + 1)]
    if len(rows) > MAX_GROUPS:
        raise ValueError("group result exceeds comparison budget")
    return rows


def reference(c: Connection, case: QueryContract) -> tuple[list[tuple], int]:
    name = case.name[:2]
    p = case.parameters
    predicates = []
    for key, op in [("start", ">="), ("end", "<")]:
        if p.get(key) is not None:
            predicates.append(f"created_at {op} %({key})s::timestamp")
    for key, col in [
        ("category_label", "label"),
        ("borough", "administrative_area"),
        ("agency_code", "agency_code"),
        ("channel", "submission_channel"),
        ("status", "status"),
    ]:
        if p.get(key) is not None:
            predicates.append(f"{col} = %({key})s")
    distance = "NULL::double precision"
    if name == "q5":
        # Exact distance for EVERY candidate, not the tested geography prefilter.
        distance = (
            "ST_Distance(position,ST_SetSRID("
            "ST_MakePoint(%(longitude)s,%(latitude)s),4326)::geography)"
        )
        predicates.append("metres <= %(radius_metres)s")
    base = f"""WITH decorated AS (
        SELECT r.*, (SELECT category_label FROM public.categories
                      WHERE category_id=r.category_id) AS label,
            (SELECT display_name FROM public.agencies a WHERE a.source_id=r.source_id
               AND a.agency_code=r.agency_code) AS agency_name,
            {distance} AS metres FROM pg_temp.cohort r),
        members AS (SELECT * FROM decorated WHERE {" AND ".join(predicates) or "TRUE"}) """
    if name in ("q1", "q5"):
        if not 1 <= p["limit"] <= MAX_GROUPS:
            raise ValueError("invalid reference page size")
        # Count before continuation/limit. Keep the sort in PostgreSQL; no radius rows in evidence.
        n = c.exec_driver_sql(base + "SELECT count(*) FROM members", p).scalar_one()
        if name == "q1":
            cols = (
                "request_id,external_request_id,agency_code,label,status,created_at,"
                "closed_at,administrative_area,submission_channel,agency_name"
            )
            sort = "created_at DESC,request_id DESC"
            anchor = (
                "WHERE (created_at,request_id)<(%(last_time)s,%(last_id)s)"
                if p["last_time"] is not None
                else ""
            )
        else:
            cols = "request_id,external_request_id,created_at,agency_code,status,metres"
            sort = "metres,request_id"
            anchor = (
                "WHERE (metres,request_id)>(%(last_distance)s,%(last_id)s)"
                if p["last_distance"] is not None
                else ""
            )
        return bounded_rows(
            c, base + f"SELECT {cols} FROM members {anchor} ORDER BY {sort} LIMIT %(limit)s", p
        ), n
    if name in ("q2", "q4"):
        keys = (
            "agency_code,label"
            if name == "q2"
            else (
                "administrative_area,community_board"
                if p["borough"] is not None
                else "administrative_area,NULL::text"
            )
        )
        sql = (
            f"SELECT {keys},count(*) FROM members GROUP BY 1,2 "
            "ORDER BY 3 DESC,1 NULLS LAST,2 NULLS LAST"
        )
        count_col = 2
    elif name == "q3":
        # Derive the median from the middle ranked value(s), independently of percentile_cont.
        sql = """, durations AS (SELECT label,status,closed_at,
             extract(epoch FROM (closed_at-created_at))/3600 AS hours FROM members),
          eligible AS (SELECT label,hours,
             row_number() OVER(PARTITION BY label ORDER BY hours) AS rn,
             count(*) OVER(PARTITION BY label) AS n FROM durations
             WHERE status='Closed' AND hours>=0),
          medians AS (SELECT label,avg(hours)::float8 AS median FROM eligible
             WHERE rn BETWEEN (n+1)/2 AND (n+2)/2 GROUP BY label),
          totals AS (SELECT label,count(*) AS population,
            count(*) FILTER(WHERE status='Closed') AS closed,
            count(*) FILTER(WHERE status='Closed' AND closed_at IS NULL) AS undated,
            count(*) FILTER(WHERE status='Closed' AND hours<0) AS negative,
            count(*) FILTER(WHERE status IS DISTINCT FROM 'Closed') AS other,
            count(*) FILTER(WHERE status='Closed' AND hours>8760) AS very_long,
            count(*) FILTER(WHERE status='Closed' AND hours>=0) AS denominator
            FROM durations GROUP BY label)
         SELECT t.*,m.median FROM totals t LEFT JOIN medians m
           ON t.label IS NOT DISTINCT FROM m.label
         ORDER BY m.median DESC NULLS LAST,t.label NULLS LAST"""
        count_col = 1
    elif name == "q6":
        sql = """SELECT make_date(extract(year FROM created_at)::int,
            extract(month FROM created_at)::int,1)::timestamp,
            count(*) FROM members GROUP BY 1 ORDER BY 1"""
        count_col = 1
    else:
        raise ValueError("unknown reference contract")
    rows = bounded_rows(c, base + sql, p)
    return rows, sum(r[count_col] for r in rows)


def verify(actual: list, expected: list) -> None:
    if len(actual) != len(expected):
        raise RuntimeError("reference count differs")
    for a, e in zip(actual, expected, strict=True):
        for x, y in zip(a, e, strict=True):
            if x != y and not (
                isinstance(x, float)
                and isinstance(y, float)
                and isclose(x, y, rel_tol=1e-12, abs_tol=1e-8)
            ):
                raise RuntimeError("reference ordered result differs")
