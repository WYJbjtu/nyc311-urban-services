"""Independent verification only. Never imported by the application or given model inputs."""

from datetime import date

from sqlalchemy import Connection

VERSION = "9767c5876521e37918c8ccc4ec73224f"


def population(c: Connection) -> dict:
    settings = c.exec_driver_sql("""SELECT current_setting('transaction_read_only'),
        current_setting('transaction_isolation'), current_setting('statement_timeout'),
        current_setting('server_version')""").one()
    if tuple(settings[:3]) != ("on", "repeatable read", "5s"):
        raise RuntimeError("Reader policy mismatch")
    rows = c.exec_driver_sql("""SELECT to_char(created_at,'YYYY-MM'), count(*),
        min(created_at::date),max(created_at::date) FROM service_requests GROUP BY 1 ORDER BY 1""")
    months = {month: [n, first.isoformat(), last.isoformat()] for month, n, first, last in rows}
    if (
        sum(row[0] for row in months.values()) != 3022059
        or months.get("2024-12") != [3406, "2024-12-31", "2024-12-31"]
        or list(months)[1:] != [f"2025-{m:02}" for m in range(1, 11)]
    ):
        raise RuntimeError("Unexpected edition")
    return {"postgres": settings[3], "months": months, "edition": VERSION}


# Inclusive calendar dates, reported board built independently from the reviewed district code.
# No application SQL fragments, query functions, group order or median implementation reused.
COHORT = """ FROM service_requests r LEFT JOIN categories k ON r.category_id=k.category_id
 WHERE r.created_at::date BETWEEN %(first)s AND %(last)s
 AND (%(borough)s::text IS NULL OR r.administrative_area=%(borough)s)
 AND (%(board)s::text IS NULL OR r.community_board=%(board)s)
 AND (%(problem)s::text IS NULL OR k.category_label=%(problem)s)"""

STATS = (
    """WITH sample AS (
 SELECT r.status, extract(epoch FROM r.closed_at - r.created_at) seconds
 """
    + COHORT
    + """), ordered AS (
 SELECT seconds, row_number() OVER(ORDER BY seconds) pos, count(*) OVER() n
 FROM sample WHERE status='Closed' AND seconds >= 0
 ) SELECT count(*) AS count, count(CASE WHEN status='Closed' THEN 1 END) AS closed,
 (SELECT count(*) FROM ordered) AS eligible,
 (SELECT (avg(seconds)/3600)::float8 FROM ordered WHERE pos IN ((n+1)/2,(n+2)/2)) hours,
 count(CASE WHEN status='Closed' AND seconds IS NULL THEN 1 END) missing_close,
 count(CASE WHEN status='Closed' AND seconds<0 THEN 1 END) negative,
 count(CASE WHEN status='Closed' AND seconds>31536000 THEN 1 END) over_year
 FROM sample"""
)

GROUPS = {
    "problems": "k.category_label",
    "agencies": "r.agency_code",
    "boroughs": "r.administrative_area",
    "districts": "r.community_board",
    "daily": "r.created_at::date::text",
    "weekly": "(created_at::date - (extract(isodow FROM created_at)::int - 1))::text",
    "monthly": "to_char(created_at,'YYYY-MM-01')",
}


def analytical(c: Connection, spec: dict, borough: str | None) -> dict:
    first, last = map(date.fromisoformat, spec["dates"])
    district = spec.get("district")
    board = f"{district % 100:02} {borough}" if district else None
    problem = spec.get("category_label")
    params = dict(first=first, last=last, borough=borough, board=board, problem=problem)
    scope = dict(
        start=str(first),
        end_inclusive=str(last),
        borough=borough,
        district=district,
        category_label=problem,
    )
    # Reviewed campaign months, not inferred from first/last observation. Only the pilot day
    # intersects December 2024, independently checked by population().
    if first >= date(2025, 1, 1) and last <= date(2025, 10, 31):
        coverage = "complete"
    elif last < date(2024, 12, 31) or first > date(2025, 10, 31):
        coverage = "unavailable"
    else:
        coverage = "partial"
    expected = {"scope": scope, "coverage": coverage}
    if coverage == "unavailable" or spec["tool"] == "get_data_coverage":
        return expected
    if spec["tool"] in {"get_closure_statistics", "get_area_summary"}:
        stats = dict(c.exec_driver_sql(STATS, params).mappings().one())
        stats["other_status"] = stats["count"] - stats["closed"]
        stats["closed_percent"] = 100 * stats["closed"] / stats["count"] if stats["count"] else None
        expected["stats"] = stats
    if spec["tool"] != "get_closure_statistics":
        dimension = spec.get("dimension", spec.get("granularity", "problems"))
        sql = f"SELECT {GROUPS[dimension]},count(*)" + COHORT + " GROUP BY 1"
        rows = list(c.exec_driver_sql(sql, params))
        if "granularity" in spec:
            rows.sort(key=lambda r: r[0])
        else:
            rows.sort(key=lambda r: (-r[1], r[0] is None, r[0]))
        limit = spec.get("limit", len(rows) if "granularity" in spec else 1)
        expected["items"] = [[label, n] for label, n in rows[:limit]]
        expected["tie_at_cut"] = bool(
            limit and len(rows) > limit and rows[limit - 1][1] == rows[limit][1]
        )
        if "dimension" in spec:
            expected["truncated"] = len(rows) > limit
    return expected


def verify(c: Connection, spec: dict) -> list[dict]:
    if spec.get("status") == "invalid_parameters":
        return []
    if spec.get("tool") == "resolve_problem":
        labels = c.exec_driver_sql(
            "SELECT category_label FROM categories WHERE "
            "strpos(lower(category_label),%s)>0 ORDER BY 1",
            (spec["name"],),
        )
        return [{"labels": list(labels.scalars())}]
    if "dates" not in spec:
        return []
    return [analytical(c, spec, borough) for borough in spec.get("compare", [spec.get("borough")])]
