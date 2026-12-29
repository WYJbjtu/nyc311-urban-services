"""Native Explore projections, with an opt-in cross-check on the sealed research stores."""

import os
import sqlite3
from contextlib import closing
from datetime import date
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest
from fastapi import FastAPI
from pydantic import ValidationError

from backend.app.api import map_layers as api
from backend.app.schemas.geography import BOROUGHS, DISTRICTS
from backend.app.schemas.map_layers import MapQuery, TractQuery
from backend.app.services import map_layers as maps

DATES = dict(start="2025-01-01", end="2025-01-02")
SURVEY = dict(metric="units", level="cdta", vintage="acs5_2024")
MARKET = dict(metric="asking", level="provider", month="2025-01", borough="BRONX")
PATH = "/api/v1/research/map"


@pytest.mark.parametrize(
    "fields",
    [
        dict(SURVEY, **DATES),
        dict(SURVEY, vintage="acs1_2025"),
        dict(SURVEY, metric="acs_rent"),
        dict(SURVEY, level="district"),
        dict(MARKET, bedrooms=3),
        dict(MARKET, bedrooms=0, metric="zori"),
        dict(MARKET, level="borough"),
        dict(MARKET, borough=None),
        dict(MARKET, **DATES),
        dict(DATES, metric="rain", level="district"),
        dict(DATES, metric="violations", level="borough", severity="D"),
        dict(DATES, metric="buildings", level="borough", end="2027-01-02"),
        dict(DATES, metric="violations", level="district", fields="buildingid"),
        dict(DATES, metric="temperature", level="station", category="MAINTENANCE"),
    ],
)
def test_rejects_incompatible_levels_and_filters(fields: dict) -> None:
    with pytest.raises(ValidationError):
        MapQuery.model_validate(fields)


def client() -> httpx.AsyncClient:
    app = FastAPI()
    app.include_router(api.router)
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://127.0.0.1")


@pytest.mark.anyio
async def test_research_only_and_local_market_disclosure(monkeypatch: pytest.MonkeyPatch) -> None:
    example = dict(
        level="neighborhood", metric="asking", borough="BRONX", label="Site", region_id="A"
    )
    records = [
        dict(example, bedrooms=None, values={"2025-01": 1234}),
        dict(example, bedrooms=0, values={"2025-01": None, "2025-02": 999}),
        dict(example, bedrooms=0, borough="BROOKLYN", values={"2025-01": 4567}),
    ]
    monkeypatch.setattr(maps.rentals, "edition", lambda _: ({}, records))
    async with client() as c:
        monkeypatch.delenv("CITYQUERY_RESEARCH", raising=False)
        assert (await c.get(PATH, params=MARKET)).status_code == 404
        assert (await c.get(PATH + "/categories")).status_code == 404
        assert (await c.get(PATH + "/boundaries", params={"borough": "BRONX"})).status_code == 404
        monkeypatch.setenv("CITYQUERY_RESEARCH", "1")
        assert (await c.get(PATH, params=dict(MARKET, export="csv"))).status_code == 422
        duplicate = [*MARKET.items(), ("month", "2025-02")]
        assert (await c.get(PATH, params=duplicate)).status_code == 422
        assert (await c.get(PATH, params=dict(MARKET, month="2024-12"))).status_code == 422
        r = await c.get(PATH, params=dict(MARKET, bedrooms=0))
        assert r.status_code == 200 and "no-store" in r.headers["cache-control"]
        assert "StreetEasy · Data Provided by Zillow Group." == r.json()["source"]
        assert r.json()["rows"] == [
            dict(code="A", name="Site", borough="BRONX", value=None, partial=True)
        ]
        assert (await c.get(PATH, params=MARKET)).json()["rows"][0]["value"] == 1234
        assert (await c.get(PATH, params=dict(MARKET, borough="QUEENS"))).json()["rows"] == []


@pytest.mark.anyio
async def test_hpd_distinct_buildings_and_verified_denominator(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    db_path = tmp_path / "housing.sqlite"
    with closing(sqlite3.connect(db_path)) as db:
        db.executescript("""
            CREATE TABLE codes(ordernumber,category,short);
            INSERT INTO codes VALUES ('601','MAINTENANCE','Test'), ('602','WATER SUPPLY','Test');
            CREATE TABLE violations(district,buildingid,covered,novissueddate,class,ordernumber);
            INSERT INTO violations VALUES
                (302,1,1,'2025-01-01','C','601'),(302,1,1,'2025-01-02','C','601'),
                (302,2,0,'2025-01-02','C','601'),(302,3,1,'2025-01-02','A','601'),
                (302,3,1,'2025-01-02','C','602'),(302,3,1,'2025-01-03','C','601');
            CREATE TABLE buildings(district,covered);
            INSERT INTO buildings VALUES (302,1),(302,0),(302,1),(302,1);
        """)
    monkeypatch.setattr(maps.housing_store, "STORE", db_path)
    receipt = dict(
        sqlite_sha256="unit-test", observed_at="2025-03-01", inventory_observed_at="2025-03-01"
    )
    monkeypatch.setattr(maps.housing_store, "edition", lambda: receipt)
    monkeypatch.setenv("CITYQUERY_RESEARCH", "1")
    q = dict(DATES, level="district", severity="C", category="MAINTENANCE")
    async with client() as c:
        assert (await c.get(PATH + "/categories")).json() == {
            "categories": ["MAINTENANCE", "WATER SUPPLY"]
        }
        bad = dict(q, metric="buildings", category="Unknown")
        assert (await c.get(PATH, params=bad)).status_code == 422
        for metric, expected in [
            ("violations", 3),
            ("buildings", 2),
            ("per_100_buildings", 200 / 3),
        ]:
            result = await c.get(PATH, params=dict(q, metric=metric))
            assert result.status_code == 200
            rows = {r["code"]: r for r in result.json()["rows"]}
            assert len(rows) == 59 and rows["302"]["value"] == pytest.approx(expected)
            assert rows["301"]["value"] == (None if metric == "per_100_buildings" else 0)
            assert not {"buildingid", "ordernumber", "lat", "lon"}.intersection(rows["302"])
        assert (rows["302"]["n"], rows["302"]["base"]) == (2, 3)

        def unavailable() -> dict:
            raise maps.Unverified

        monkeypatch.setattr(maps.housing_store, "edition", unavailable)
        assert (await c.get(PATH, params=dict(q, metric="violations"))).status_code == 503


def test_cdta_whole_tract_sum_and_margin(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    path = tmp_path / "acs.sqlite"
    with closing(sqlite3.connect(path)) as db:
        db.executescript("""
            CREATE TABLE estimates(geoid,variable,estimate,moe);
            INSERT INTO estimates VALUES ('a','B25001_001',100,3),('b','B25001_001',15,4);
        """)
    monkeypatch.setattr(maps.profiles, "snapshot", lambda _: (path, "local"))
    monkeypatch.setattr(
        maps, "cdtas", lambda: {"BK02": dict(district=302, name="BK02", tracts=["a", "b"])}
    )
    (row,) = maps.project(MapQuery(**SURVEY)).rows
    assert (row.code, row.borough, row.value, row.moe) == ("BK02", "BROOKLYN", 115, 5)
    with pytest.raises(maps.Unverified):
        maps._outlines(b"not approved geometry")


@pytest.mark.parametrize("metric", ["requests", "acs_rent", "violations"])
def test_tracts_reject_non_additive_or_non_survey_measures(metric: str) -> None:
    with pytest.raises(ValidationError):
        TractQuery(cdta="BK13", metric=metric)


@pytest.mark.integration
@pytest.mark.skipif(os.getenv("CITYQUERY_RESEARCH") != "1", reason="requires local research stores")
def test_shoreline_tracts_reconcile_with_all_regular_cdtas() -> None:
    from backend.app.db.reader import Reader, create_pool

    pool = create_pool()
    try:
        with Reader(pool).snapshot() as c:
            for metric in ("population", "units"):
                counts = maps.project(MapQuery.model_validate(dict(SURVEY, metric=metric)))
                total = 0
                for row in counts.rows:
                    result = maps.survey_tracts(c, TractQuery(cdta=row.code, metric=metric))
                    assert result["unmapped"] == (["36047990100"] if row.code == "BK13" else [])
                    assert sum(r["value"] for r in result["items"]) == row.value
                    assert all(
                        set(r) == {"code", "anchor", "geometry", "value", "moe"}
                        for r in result["items"]
                    )
                    total += len(result["items"])
                assert total == 2304
    finally:
        pool.dispose()


def test_station_values_do_not_impute_or_spread_over_districts(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    site = SimpleNamespace(id="S", name="Example", borough=None, lon=-74, lat=40.8)
    monkeypatch.setattr(maps.weather, "edition", lambda: "approved")
    values = {("S", date(2025, 1, 1)): (0, False)}
    monkeypatch.setattr(maps.weather, "load", lambda _: ([site], values))
    rain = MapQuery(metric="rain", level="station", **DATES)
    (row,) = maps.project(rain).rows
    assert row.value == 0 and row.n == 1 and row.partial and row.borough is None
    values["S", date(2025, 1, 2)] = (12, False)
    assert maps.project(rain).rows[0].value == 12
    assert maps.project(MapQuery(metric="temperature", level="station", **DATES)).rows[0].value == 6
    values.clear()
    assert maps.project(rain).rows == []


@pytest.mark.integration
@pytest.mark.anyio
@pytest.mark.skipif(
    os.getenv("CITYQUERY_RESEARCH") != "1", reason="requires sealed local research editions"
)
async def test_native_areas_and_direct_series_agree_with_reviewed_data() -> None:
    async with client() as c:

        async def rows(**params: object) -> list[dict]:
            response = await c.get(PATH, params=params)
            assert response.status_code == 200
            return response.json()["rows"]

        by_code = {r["code"]: r for r in await rows(**SURVEY)}
        ids = set()
        for b in BOROUGHS:
            areas = (await c.get(PATH + "/boundaries", params={"borough": b})).json()["items"]
            for a in areas:
                assert by_code[a["code"]]["borough"] == a["borough"] == b
                assert a["geometry"]["type"] in {"Polygon", "MultiPolygon"}
                ids.add(a["district"])
        assert ids == set(DISTRICTS) and len(by_code) == 59
        with maps.snapshot(maps.housing_store.STORE) as db:
            issuance = "novissueddate BETWEEN '2025-01-01' AND '2025-01-02'"
            expected = db.execute(f"SELECT count(*) FROM violations WHERE {issuance}").fetchone()[0]
        counts = await rows(metric="violations", level="borough", **DATES)
        assert len(counts) == 5 and sum(r["value"] for r in counts) == expected
        for metric in ("temperature", "rain"):
            station = await rows(metric=metric, level="station", **DATES)
            assert station and all(1 <= r["n"] <= 2 for r in station)
        for metric, level in (("asking", "neighborhood"), ("zori", "zip")):
            query = maps.rentals.Rental(
                metric=metric, level=level, boroughs=["BRONX"], start="2025-01", end="2025-01"
            )
            source = maps.rentals.analyze(query, "R1")
            mapped = await rows(**dict(MARKET, metric=metric))
            assert {r["code"]: r["value"] for r in mapped} == {
                r.region_id: r.metrics[metric] for r in source.rows
            }
