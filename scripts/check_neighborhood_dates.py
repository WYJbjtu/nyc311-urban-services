"""Verify the installed review API against independent fact-first SQL. No PIP or writes."""

import json
from datetime import date, timedelta

import httpx
from sqlalchemy import Connection

from backend.app.db.migration_target import ROOT
from backend.app.db.reader import Reader, create_pool
from backend.app.services.spatial_version import SPECIAL

BASE = "http://127.0.0.1:18732/api/v1/"
OUT = ROOT / ".local/neighborhood/date-parity.json"
# Deliberately do not use the service's SQL, derived district/month predicate,
# percentile_cont, region parser, or half-open interval conversion in this oracle.
ORACLE = """WITH cohort AS MATERIALIZED (
 SELECT a.nta,r.status,r.closed_at-r.created_at duration,c.category_label
 FROM public.service_requests r LEFT JOIN cq_spatial.assignment a USING(request_id)
 LEFT JOIN public.categories c USING(category_id)
 WHERE r.administrative_area=%(borough)s AND r.community_board=%(board)s
 AND r.created_at::date BETWEEN %(start)s AND %(through)s
), tallies AS (SELECT nta,count(*) n,count(*) FILTER(WHERE status='Closed') closed
 FROM cohort GROUP BY nta), ranked AS (
 SELECT nta,extract(epoch FROM duration)/3600 hours,row_number() OVER w i,
 count(*) OVER (PARTITION BY nta) n FROM cohort WHERE status='Closed' AND duration>=interval '0'
 WINDOW w AS (PARTITION BY nta ORDER BY duration)), med AS (
 SELECT nta,round(avg(hours),1) median FROM ranked WHERE n>=100 AND i IN ((n+1)/2,(n+2)/2)
 GROUP BY nta), problems AS (SELECT nta,category_label,rank() OVER
 (PARTITION BY nta ORDER BY count(*) DESC) pos,count(*) n FROM cohort GROUP BY nta,category_label),
 leaders AS (SELECT nta,CASE WHEN count(*)=1 THEN max(category_label) END leader FROM problems
 WHERE pos=1 AND n>=100 GROUP BY nta)
 SELECT t.*,median,leader FROM tallies t LEFT JOIN med USING(nta) LEFT JOIN leaders USING(nta)"""
CASES = [
    ("2025-10-15", "2025-10-15", "complete"),
    ("2025-10-10", "2025-10-16", "complete"),
    ("2025-10-10", "2025-10-20", "complete"),
    ("2025-09-20", "2025-10-10", "complete"),
    ("2025-03-12", "2025-06-18", "complete"),
    ("2025-01-01", "2025-10-31", "complete"),
    ("2024-12-31", "2024-12-31", "partial"),
    ("2024-12-31", "2025-01-10", "partial"),
    ("2024-12-31", "2025-10-31", "partial"),  # Entire observed edition, including pilot.
    ("2025-11-01", "2025-11-07", "unavailable"),
]


def verify(c: Connection, client: httpx.Client, district: int, borough: str, case: tuple) -> int:
    start, through, state = case
    end = date.fromisoformat(through) + timedelta(days=1)
    p = dict(start=start, end=end.isoformat(), borough=borough, district=district)
    raw = c.exec_driver_sql(
        ORACLE, dict(**p, through=through, board=f"{district % 100:02} {borough}")
    ).mappings()
    cells = {r["nta"]: r for r in raw}
    visible = sorted(
        ((r["n"], k) for k, r in cells.items() if k and k not in SPECIAL and r["n"] >= 100)
    )
    hidden = [r["n"] for k, r in cells.items() if (r["n"], k) not in visible]
    if visible and hidden and (len(hidden) == 1 or sum(hidden) < 100):
        visible.pop(0)
    expected = {k: n for n, k in visible}
    response = client.get("neighborhood/areas", params=p)
    response.raise_for_status()
    data = response.json()
    assert data["items"] == [dict(code=k, count=n) for k, n in sorted(expected.items())]
    observed = bool(cells) or state == "complete"
    unlocated = cells[None]["n"] if None in cells else 0
    assert data["coverage"] == dict(
        availability=state,
        district_total=sum(r["n"] for r in cells.values()) if observed else None,
        published=sum(expected.values()) if observed else None,
        not_located=unlocated
        if observed and not (cells.keys() - expected.keys() - {None}) and not 0 < unlocated < 100
        else None,
    )
    for k, n in expected.items():
        d = client.get(f"neighborhood/areas/{k}", params=p).raise_for_status().json()
        assert set(d) == {
            "code",
            "name",
            "count",
            "availability",
            "median_hours",
            "closed_percent_band",
            "leading_problem",
        }
        r = cells[k]
        closed = r["closed"]
        assert d["code"] == k and d["count"] == n and d["availability"] == state
        assert d["closed_percent_band"] == (
            5 * ((40 * closed + n) // (2 * n)) if min(closed, n - closed) >= 100 else None
        )
        assert d["leading_problem"] == r["leader"]
        assert d["median_hours"] == (float(r["median"]) if r["median"] is not None else None)
    hidden_code = next((k for k in cells if k and k not in expected), "ZZ9999")
    blocked = client.get(f"neighborhood/areas/{hidden_code}", params=p)
    assert blocked.status_code == 404 and blocked.json()["detail"] == (
        "no_verified_coverage" if state == "unavailable" else "area_not_disclosed"
    )
    return len(expected)


def check() -> None:
    pool = create_pool()
    cases = []
    try:
        with (
            Reader(pool).snapshot() as c,
            httpx.Client(base_url=BASE, timeout=10, trust_env=False) as client,
        ):
            assert client.get("spatial-mode").json() == {"local_review": True}
            assert client.get("dataset").json()["accepted_count"] == 3022059
            for b, d in [("BROOKLYN", 302), ("BRONX", 201), ("MANHATTAN", 112), ("QUEENS", 407)]:
                for case in CASES:
                    cards = verify(c, client, d, b, case)
                    cases.append(dict(district=d, start=case[0], through=case[1], cards=cards))
                print(d, "verified", flush=True)
            p = dict(start="2025-10-10", end="2025-10-17", borough="BROOKLYN", district=302)
            for route, extra in [
                ("neighborhood/areas", {"category_label": "Noise"}),
                ("neighborhood/areas", {"end": p["start"]}),
                ("neighborhood/areas/BK0202", {"channel": "Phone"}),
                ("requests", {"area": "BK0202"}),
                ("atlas/summary", {"area": "BK0202"}),
            ]:
                assert client.get(route, params={**p, **extra}).status_code == 422
            assert (
                client.get("neighborhood/boundaries", params={"area": "BK0202"}).status_code == 422
            )
            assert set(client.get("neighborhood/tract-context", params=p).json()["items"][0]) == {
                "type",
                "coordinates",
            }
    finally:
        pool.dispose()
    OUT.write_text(json.dumps(cases, indent=2) + "\n")
    print(len(cases), "cohorts;", sum(x["cards"] for x in cases), "released cards")


if __name__ == "__main__":
    check()
