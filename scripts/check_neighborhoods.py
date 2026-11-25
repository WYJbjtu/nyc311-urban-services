"""Independent unsplit-polygon oracle & loopback API checks. No fact writes."""

import json
import statistics
import time

import httpx
from sqlalchemy import Connection

from backend.app.db.migration_target import ROOT, project_connection

BASE = "http://127.0.0.1:18732/api/v1/"
OUT = ROOT / ".local/neighborhood/parity.json"
SAMPLE = """
WITH sample AS MATERIALIZED (
    SELECT * FROM service_requests TABLESAMPLE SYSTEM(0.1) REPEATABLE(25)
), test AS (
    SELECT s.request_id,g.kind,count(p.code) n,min(p.code) code FROM sample s
    CROSS JOIN (VALUES ('nta'),('tract'),('district')) g(kind)
    LEFT JOIN polygons p ON p.kind=g.kind
        AND ST_Covers(p.geom,ST_Transform(s.position::geometry,2263))
    GROUP BY 1,2
), comparison AS (
    SELECT n,CASE WHEN n=1 THEN code END expected,
        CASE kind WHEN 'nta' THEN nta WHEN 'tract' THEN tract ELSE geographic_cd END actual,
        CASE kind WHEN 'nta' THEN n_nta WHEN 'tract' THEN n_tract ELSE n_cd END observed
    FROM test JOIN cq_spatial.assignment USING(request_id)
) SELECT count(*),count(*) FILTER(WHERE n<>observed OR actual IS DISTINCT FROM expected)
FROM comparison
"""
ORACLE = """
CREATE TEMP TABLE oracle ON COMMIT DROP AS
SELECT r.status,r.closed_at-r.created_at duration,c.category_label,CASE WHEN cnt=1 THEN hit END nta
FROM service_requests r LEFT JOIN categories c USING(category_id)
CROSS JOIN LATERAL (SELECT count(*) cnt,min(code) hit FROM polygons p WHERE kind='nta'
    AND ST_Covers(p.geom,ST_Transform(r.position::geometry,2263))) m
WHERE r.administrative_area=%(borough)s AND r.community_board=%(board)s
AND r.created_at>=%(start)s AND r.created_at<%(end)s
"""
MEDIAN = """
WITH ranked AS (SELECT extract(epoch FROM duration)/3600 hours,
    row_number() OVER (ORDER BY duration) i,count(*) OVER () n FROM oracle
    WHERE nta=%s AND status='Closed' AND duration>=interval '0')
SELECT round(avg(hours),1) FROM ranked WHERE n>=100 AND i IN ((n+1)/2,(n+2)/2)
"""


def verify_card(c: Connection, k: str, d: dict) -> None:
    assert set(d) == {
        "code",
        "name",
        "count",
        "leading_problem",
        "closed_percent_band",
        "median_hours",
    }
    problem = c.exec_driver_sql(
        "SELECT category_label,count(*) FROM oracle WHERE nta=%s "
        "GROUP BY 1 ORDER BY 2 DESC LIMIT 2",
        (k,),
    ).all()
    unique_leader = len(problem) == 1 or problem[1][1] != problem[0][1]
    expected = problem[0][0] if problem[0][1] >= 100 and unique_leader else None
    assert d["leading_problem"] == expected
    n, closed = c.exec_driver_sql(
        "SELECT count(*),count(*) FILTER(WHERE status='Closed') FROM oracle WHERE nta=%s", (k,)
    ).one()
    assert d["closed_percent_band"] == (
        5 * int(20 * closed / n + 0.5) if min(closed, n - closed) >= 100 else None
    )
    median = c.exec_driver_sql(MEDIAN, (k,)).scalar_one()
    assert d["median_hours"] == (float(median) if median is not None else None)


def verify_month(c: Connection, client: httpx.Client, params: dict) -> dict:
    sql = c.exec_driver_sql
    sql(ORACLE, {**params, "board": f"{params['district'] % 100:02} {params['borough']}"})
    counts = dict(sql("SELECT nta,count(*) FROM oracle GROUP BY nta").all())
    times = {}

    def get(path: str) -> dict:
        tests = []
        for _ in range(3):
            t = time.perf_counter()
            resp = client.get("neighborhood/" + path, params=params)
            resp.raise_for_status()
            tests.append((time.perf_counter() - t) * 1000)
        times[path] = round(statistics.median(tests), 2)
        return resp.json()

    data = get("areas")
    assert data["coverage"]["district_total"] == sum(counts.values())
    visible = {r["code"] for r in data["items"]}
    hidden = set(counts) - visible
    if hidden:
        assert sum(counts[k] for k in hidden) >= 100 or not visible
    for k in hidden:
        if k:
            assert client.get("neighborhood/areas/" + k, params=params).status_code == 404
    for area in data["items"]:
        assert set(area) == {"code", "name", "anchor", "count", "geometry"}
        k = area["code"]
        d = get("areas/" + k)
        assert counts[k] == area["count"] == d["count"] and counts[k] >= 100
        verify_card(c, k, d)
    assert get("tract-context")["items"]
    sql("DROP TABLE pg_temp.oracle")
    return dict(
        district=params["district"],
        month=params["start"],
        cohort=sum(counts.values()),
        published=len(visible),
        median_http_ms=times,
    )


def check() -> None:
    cases = []
    with (
        project_connection() as c,
        c.begin(),
        httpx.Client(base_url=BASE, timeout=10, trust_env=False) as client,
    ):
        c.exec_driver_sql(
            "SET TRANSACTION ISOLATION LEVEL REPEATABLE READ; "
            "SET LOCAL statement_timeout='120s'; SET LOCAL temp_file_limit='1GB'"
        )
        c.exec_driver_sql(
            "CREATE TEMP TABLE polygons ON COMMIT DROP AS "
            "SELECT kind,code,geom FROM cq_spatial.area; "
            "CREATE INDEX ON polygons USING gist(geom); ANALYZE polygons"
        )
        comparisons, mismatches = c.exec_driver_sql(SAMPLE).one()
        assert comparisons > 0 and mismatches == 0
        for borough, code, month, end in [
            ("BROOKLYN", 302, "2025-10-01", "2025-11-01"),
            ("BRONX", 201, "2025-10-01", "2025-11-01"),
            ("QUEENS", 407, "2025-01-01", "2025-02-01"),
        ]:
            params = dict(start=month, end=end, borough=borough, district=code)
            cases.append(verify_month(c, client, params))
        for route, param in [
            ("neighborhood/areas", {"category_label": "Noise"}),
            ("neighborhood/areas", {"start": "2025-01-02"}),
            ("requests", {"area": "QN0701"}),
            ("atlas/summary", {"area": "QN0701"}),
        ]:
            assert client.get(route, params={**params, **param}).status_code == 422
    OUT.write_text(
        json.dumps(
            dict(sample_area_comparisons=comparisons, mismatches=mismatches, cases=cases), indent=2
        )
        + "\n"
    )


if __name__ == "__main__":
    check()
