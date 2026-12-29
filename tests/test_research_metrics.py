"""Synthetic workspace contracts and opt-in checks on the accepted local research editions."""

import os
import sqlite3
from contextlib import closing
from datetime import date
from pathlib import Path
from typing import Self

import duckdb
import httpx
import pytest
from fastapi import FastAPI
from pydantic import ValidationError

from backend.app.api import research_metrics as api
from backend.app.db.research import bind
from backend.app.schemas.research_metrics import MetricQuery
from backend.app.services import research_metrics as metrics

START = "2025-01-01"
END = "2026-12-31"
SCOPE = dict(start=START, end=END, borough="BRONX")
VERIFIED = dict(first=START, last="2026-12-22", complete_through="2026-11-30")
STATUS = [
    dict(id="311", **VERIFIED),
    dict(id="weather", **VERIFIED),
    dict(id="hpd", **(VERIFIED | {"first": "2025-01-02", "scoped_from": START})),
    dict(id="acs1", edition="published"),
    dict(id="streeteasy", edition="approved"),
]


def test_calendar_windows_preserve_partial_edges_and_do_not_merge_years() -> None:
    q = MetricQuery(metric="requests", grain="quarter", **SCOPE)
    periods = metrics.periods(q)
    assert [p.label for p in periods] == [
        f"{year}-Q{i}" for year in (2025, 2026) for i in range(1, 5)
    ]
    assert all(not p.partial and len(list(p.months())) == 3 for p in periods)
    assert sum(len(list(p.days())) for p in periods) == 730
    q = MetricQuery(metric="requests", start="2025-12-20", end="2026-02-01", grain="month")
    assert [(p.label, p.partial) for p in metrics.periods(q)] == [
        ("2025-12", True),
        ("2026-01", False),
        ("2026-02", True),
    ]


@pytest.mark.parametrize(
    "changes",
    [
        {"start": "2025-01-01T00:00:00"},
        {"end": "2027-01-02"},
        {"end": "2024-12-31"},
        {"borough": "NYC"},
        {"category": "not in catalog"},
        {"metric": "rain", "category": "HEAT/HOT WATER"},
        {"metric": "population", "grain": "month"},
        {"metric": "buildings"},
        {"sql": "select 1"},
    ],
)
def test_rejects_unknown_or_unbounded_queries(changes: dict) -> None:
    with pytest.raises(ValidationError):
        MetricQuery.model_validate({"metric": "requests", **SCOPE, **changes})


def test_query_uses_bound_filters_and_exact_wall_date_including_last_second() -> None:
    with duckdb.connect(":memory:") as db:
        db.execute("""CREATE TABLE categories AS
                SELECT 1 AS category_id, 'HEAT/HOT WATER' AS category_label;
            CREATE TABLE service_requests(
                administrative_area VARCHAR, created_at TIMESTAMP, category_id INTEGER);
            INSERT INTO service_requests VALUES
                ('BRONX','2025-01-01',1), ('BRONX','2025-01-01 23:59:59',1),
                ('BRONX','2025-01-01 16:30:00',2), ('BRONX','2025-01-02',1),
                ('QUEENS','2025-01-01',1), (NULL,'2025-01-01',1)""")

        class Local:
            def exec_driver_sql(self, sql: str, params: dict) -> Self:
                assert "HEAT/HOT WATER" not in sql
                self.rows = db.execute(*bind(sql, params)).fetchall()
                return self

            def all(self) -> list:
                return self.rows

        q = MetricQuery(
            metric="requests", start=START, end=START, category="HEAT/HOT WATER", borough="BRONX"
        )
        assert metrics.daily_requests(Local(), q) == {("BRONX", date(2025, 1, 1)): 2}
        q = MetricQuery(metric="requests", start=START, end=START)
        assert metrics.daily_requests(Local(), q) == {
            ("BRONX", date(2025, 1, 1)): 3,
            ("QUEENS", date(2025, 1, 1)): 1,
        }


def test_no_observations_are_zero_only_for_complete_dates() -> None:
    q = MetricQuery(
        metric="requests", start="2026-11-01", end="2027-01-31", grain="month", borough="BRONX"
    )
    result = metrics.project(q, {("BRONX", date(2026, 12, 22)): 3}, STATUS)
    assert [(r.value, r.partial) for r in result.rows] == [(0, False), (3, True), (None, True)]
    assert any("2026-12-22" in s for s in result.notes)
    for hole in ["2026-11", "2026-11-07"]:
        gap = metrics.project(q, {}, [dict(id="311", **VERIFIED, missing=[hole])])
        assert gap.rows[0].value is None and gap.rows[0].partial


def test_same_acs_estimate_is_reused_for_both_years(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "acs.sqlite"
    with closing(sqlite3.connect(path)) as db:
        db.executescript("""CREATE TABLE estimates(geoid,variable,estimate,moe);
            INSERT INTO estimates VALUES ('36005','B01003_001',20000,NULL),
            ('36005','B25001_001',5000,20),('36005','B25064_001',1200,50)""")
    monkeypatch.setattr(
        metrics.acs_store,
        "annual_snapshot",
        lambda: (path, {"period": [START, "2025-12-31"], "source_fingerprint": "published"}),
    )
    counts = {("BRONX", date(2025, 1, 1)): 120, ("BRONX", date(2026, 1, 1)): 180}
    for metric, base in [("per_home", 5000), ("per_person", 20000)]:
        result = metrics.project(MetricQuery(metric=metric, grain="month", **SCOPE), counts, STATUS)
        for row, expected in zip([result.rows[0], result.rows[12]], [120, 180], strict=True):
            assert row.value == expected * 1000 / base and row.base == base and row.n == expected
    rent = metrics.project(MetricQuery(metric="acs_rent", **SCOPE), {}, STATUS).rows[0]
    assert (rent.period, rent.value, rent.moe) == ("2025-01-01/2025-12-31", 1200, 50)


def test_notices_are_counted_by_issuance_with_informational_separate(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "hpd.sqlite"
    with closing(sqlite3.connect(path)) as db:
        db.executescript("""CREATE TABLE violations(boroid INTEGER,novissueddate TEXT,class TEXT);
            INSERT INTO violations VALUES (2,'2025-01-02','I'),(2,'2025-01-03','C'),
            (2,'2025-03-15','A'),(2,'2026-01-02','B'),(1,'2025-01-02','C')""")
    monkeypatch.setattr(metrics.housing_store, "STORE", path)
    monkeypatch.setattr(metrics.housing_store, "edition", lambda: {"sqlite_sha256": "first"})
    result = metrics.project(MetricQuery(metric="severity", grain="quarter", **SCOPE), {}, STATUS)
    assert {r.series: r.value for r in result.rows[:4]} == {"A": 1, "B": 0, "C": 1, "I": 1}
    assert all(r.base == 3 and not r.partial for r in result.rows[:4])
    assert result.rows[17].period == "2026-Q1" and result.rows[17].value == 1
    q = MetricQuery(metric="class_c", **SCOPE)
    hits = metrics.notice_counts.cache_info().hits
    result = metrics.project(q, {}, STATUS)
    assert result.rows[0].value == 1 and result.rows[0].partial
    assert metrics.notice_counts.cache_info().hits == hits + 1
    with closing(sqlite3.connect(path)) as db:
        db.executescript("INSERT INTO violations VALUES(2,'2026-12-15','C')")
    monkeypatch.setattr(metrics.housing_store, "edition", lambda: {"sqlite_sha256": "refreshed"})
    assert metrics.project(q, {}, STATUS).rows[0].value == 2
    rows = metrics.project(MetricQuery(metric="severity", grain="month", **SCOPE), {}, STATUS).rows
    assert [r.value for r in rows[-4:]] == [0, 0, 1, 0] and all(r.partial for r in rows[-4:])


def test_association_matches_days_not_row_positions(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "weather.sqlite"
    with closing(sqlite3.connect(path)) as db:
        db.executescript("""CREATE TABLE area_daily(borough,date,variable,value,unit);
            INSERT INTO area_daily VALUES ('BRONX','2026-11-27','TAVG',3,'degC'),
            ('BRONX','2026-11-29','TAVG',2,'degC'),('BRONX','2026-11-30','TAVG',1,'degC'),
            ('BRONX','2026-12-01','TAVG',8,'degC'),('BRONX','2026-11-27','PRCP',0,'mm')""")
    monkeypatch.setattr(metrics.weather, "edition", lambda: "verified")
    monkeypatch.setattr(metrics.weather, "stores", lambda: [path, path])
    counts = {("BRONX", date(2026, 11, k)): n for k, n in [(27, 10), (28, 300), (29, 20), (30, 30)]}
    q = MetricQuery(
        metric="association", start="2026-11-27", end="2026-12-01", grain="month", borough="BRONX"
    )
    result = metrics.project(q, counts, STATUS)
    assert [(r.n, r.r) for r in result.correlations] == [(3, -1)]
    gap = metrics.project(
        q, counts, [dict(id="311", **VERIFIED, missing=["2026-11-29"]), STATUS[1]]
    )
    assert [(r.n, r.r) for r in gap.correlations] == [(2, None)]
    assert [r.value for r in result.rows if r.series == "requests"] == [360, None]
    assert [r.value for r in result.rows if r.series == "temperature"] == [2, 8]
    assert all(r.partial for r in result.rows)
    rain = metrics.project(q.model_copy(update={"metric": "rain"}), {}, STATUS)
    assert [(r.value, r.n) for r in rain.rows] == [(0, 1), (None, 0)]


def client_for(app: FastAPI) -> httpx.AsyncClient:
    return httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://127.0.0.1:18733"
    )


@pytest.mark.anyio
async def test_research_route_rejects_exports_and_preserves_market_gaps(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    data = dict(
        level="borough",
        metric="asking",
        borough="BRONX",
        bedrooms=None,
        values={"2025-01": 100, "2025-03": 300},
    )
    monkeypatch.setattr(
        metrics.rentals,
        "edition",
        lambda _: ({"path": "approved/market.json"}, [data, dict(data, bedrooms=1)]),
    )
    monkeypatch.setattr(api, "render", lambda q, counts: metrics.project(q, counts, STATUS))
    app = FastAPI()
    app.state.reader = None
    app.include_router(api.router)
    path = "/api/v1/research/metrics"
    params = dict(metric="asking", start=START, end="2025-03-31", grain="month", borough="BRONX")
    async with client_for(app) as client:
        monkeypatch.delenv("CITYQUERY_RESEARCH", raising=False)
        assert (await client.get(path, params=params)).status_code == 404
        monkeypatch.setenv("CITYQUERY_RESEARCH", "1")
        assert (await client.get(path, params=dict(params, export="csv"))).status_code == 422
        repeated = [*params.items(), ("start", "2025-02-01")]
        assert (await client.get(path, params=repeated)).status_code == 422
        response = await client.get(path, params=params)
        assert response.status_code == 200 and "no-store" in response.headers["cache-control"]
        body = response.json()
        assert metrics.rentals.ATTRIBUTION in body["source"]
        assert [r["value"] for r in body["rows"]] == [100, None, 300]
        response = await client.get(path, params=dict(params, grain="quarter"))
        quarter = response.json()["rows"][0]
        assert (quarter["value"], quarter["n"], quarter["partial"]) == (200, 2, True)
        monkeypatch.setattr(
            metrics.rentals, "edition", lambda _: ({"path": "new/market.json"}, [data])
        )
        assert (await client.get(path, params=params)).status_code == 503


@pytest.mark.integration
@pytest.mark.anyio
@pytest.mark.skipif(
    os.getenv("CITYQUERY_RESEARCH") != "1", reason="requires sealed research stores"
)
async def test_accepted_workspaces_against_independent_borough_totals() -> None:
    from backend.app.db import research
    from backend.app.db.reader import Reader

    app = FastAPI()
    app.include_router(api.router)
    pool = research.pool()
    app.state.reader = Reader(pool)
    try:
        params = dict(start="2025-01-01", end="2026-11-30", borough="BRONX")
        with research.snapshot(pool) as c:
            counts = dict(
                c.exec_driver_sql("""SELECT year(created_at),count(*)
                FROM service_requests WHERE administrative_area='BRONX'
                AND created_at >= timestamp '2025-01-01' AND created_at < timestamp '2026-12-01'
                GROUP BY 1""").all()
            )
        with metrics.snapshot(metrics.acs_store.annual_snapshot()[0]) as db:
            population = db.execute(
                "SELECT estimate FROM estimates WHERE geoid='36005' AND variable='B01003_001'"
            ).fetchone()[0]
        with metrics.snapshot(metrics.housing_store.STORE) as db:
            class_c = db.execute(
                "SELECT count(*) FROM violations WHERE boroid=2 AND class='C' "
                "AND novissueddate BETWEEN '2025-01-01' AND '2026-11-30'"
            ).fetchone()[0]
        with metrics.snapshot(metrics.weather.stores()[1]) as db:
            days, temp = db.execute(
                "SELECT count(*),avg(value) FILTER (WHERE date LIKE '2026-11-%') "
                "FROM area_daily WHERE borough='BRONX' AND variable='TAVG' "
                "AND date BETWEEN '2025-01-01' AND '2026-11-30'"
            ).fetchone()
        async with client_for(app) as client:

            async def get(metric: str, grain: str = "month") -> dict:
                response = await client.get(
                    "/api/v1/research/metrics", params=dict(params, metric=metric, grain=grain)
                )
                assert response.status_code == 200
                return response.json()

            rows = (await get("per_person"))["rows"]
            assert len(rows) == 23 and {r["base"] for r in rows} == {population}
            for year, n in counts.items():
                rate = sum(r["value"] for r in rows if r["period"].startswith(str(year)))
                assert rate == pytest.approx(n * 1000 / population)
            rows = (await get("severity", "quarter"))["rows"]
            assert sum(r["value"] for r in rows if r["series"] == "C") == class_c
            result = await get("association")
            assert result["correlations"][0]["n"] == days
            assert result["rows"][-1]["value"] == pytest.approx(temp)
    finally:
        pool.dispose()
