import asyncio
from threading import Event
from typing import Any

import httpx
import pytest
from fastapi import HTTPException
from pydantic import ValidationError
from sqlalchemy.exc import IntegrityError

from backend.app.api.neighborhood import read
from backend.app.db import reader
from backend.app.db.migration_target import project_connection
from backend.app.schemas.neighborhood import AreaWindow
from backend.app.services.neighborhood import availability, edition, partition, release
from backend.app.services.spatial_version import BOUNDARY, DATASET, METHOD
from scripts.build_neighborhoods import BATCH, DDL

GOOD = dict(start="2025-10-01", end="2025-11-01", district=302, borough="BROOKLYN")


def test_release_complements() -> None:
    shown, coverage = release({"aa": 100, "ab": 99, "ac": 200})
    assert shown == {"ac": 200} and coverage["not_located"] is None
    assert release({"aa": 100, "ab": 99, None: 5})[0] == {"aa": 100}
    assert not release({"aa": 7})[0]
    assert not release({"QN8081": 900})[0]  # A special area never becomes a neighborhood.
    assert release({"aa": 100, "ab": 100})[1]["published"] == 200


@pytest.mark.parametrize(
    "bad",
    [
        {"category_label": "Noise"},
        {"area": "free-form"},
        {"end": "2025-09-30"},
        {"end": "2025-10-01"},
        {"end": "2026-12-01"},
        {"start": "2025-09-31"},
        {"borough": "BRONX"},
        {"start": "2025-10-01T08:30"},
    ],
)
def test_review_window_rejections(bad: dict) -> None:
    with pytest.raises(ValidationError):
        AreaWindow(**{**GOOD, **bad})


@pytest.mark.anyio
async def test_normal_origin_has_no_review_api(api: httpx.AsyncClient) -> None:
    assert (await api.get("spatial-mode")).json() == {"local_review": False}
    assert (await api.get("neighborhood/areas", params=GOOD)).status_code == 404
    for route in ("requests", "atlas/facets", "atlas/summary", "atlas/groups/problems"):
        assert (await api.get(route, params={**GOOD, "area": "BK0202"})).status_code == 422


def test_assignment_boundaries_and_invalidation(scratch_db: str) -> None:
    with project_connection(scratch_db) as c, c.begin():
        sql = c.exec_driver_sql
        sql(DDL)
        sql("""CREATE TABLE service_requests(request_id bigint,created_at timestamp,
          administrative_area text, community_board text,position geography(Point,4326));
          CREATE TABLE categories(category_id int);
          CREATE TEMP TABLE boards(code int,borough text,board text);
          INSERT INTO boards VALUES(201,'BRONX','01 BRONX'),(202,'BRONX','02 BRONX');
          INSERT INTO service_requests SELECT i,'2025-10-15','BRONX',
          CASE WHEN i=2 THEN '02 BRONX' ELSE '01 BRONX' END,
          CASE WHEN i<>4 THEN ST_SetSRID(ST_Point(-74.0+d,40.7),4326)::geography END
          FROM (VALUES(1,-0.001),(2,-0.001),(3,0),(4,0),(5,0.05)) v(i,d);
          CREATE TEMP TABLE pieces AS WITH center AS (
           SELECT ST_Transform(position::geometry,2263) p FROM service_requests WHERE request_id=3
          ) SELECT 'nta' kind,code,ST_MakeEnvelope(ST_X(p)+lo,ST_Y(p)-1000,
           ST_X(p)+hi,ST_Y(p)+1000,2263) geom FROM center CROSS JOIN
           (VALUES ('A',-1000,0),('A',-1000,0),('B',0,1000)) v(code,lo,hi)""")
        sql(BATCH, {"lo": 1, "hi": 5})
        assert sql(
            "SELECT district,has_point,nta,n_nta FROM cq_spatial.assignment ORDER BY request_id"
        ).all() == [
            (201, True, "A", 1),
            (202, True, "A", 1),
            (201, True, None, 2),
            (201, False, None, 0),
            (201, True, None, 0),
        ]
        with pytest.raises(IntegrityError), c.begin_nested():
            sql(
                "INSERT INTO cq_spatial.area VALUES ('nta','X','X','X',NULL,"
                "ST_GeomFromText('MULTIPOLYGON(((0 0,1 1,0 1,1 0,0 0)))',2263))"
            )
        sql(
            "INSERT INTO cq_spatial.edition VALUES(true,true,%s,%s,%s,ARRAY['2025-10-01'::date])",
            (DATASET, BOUNDARY, METHOD),
        )
        for table in (
            "public.service_requests",
            "public.categories",
            "cq_spatial.assignment",
            "cq_spatial.area",
        ):
            sql(
                "CREATE TRIGGER cq_spatial_dirty AFTER INSERT OR UPDATE OR DELETE OR TRUNCATE "
                f"ON {table} FOR EACH STATEMENT EXECUTE FUNCTION cq_spatial.invalidate()"
            )
        months = edition(c)
        for start, end, state, total in [
            ("2025-10-15", "2025-10-16", "complete", 0),  # Brooklyn, not the Bronx
            ("2025-09-30", "2025-10-16", "partial", None),
            ("2025-12-01", "2026-01-01", "unavailable", None),
        ]:
            q = AreaWindow(**{**GOOD, "start": start, "end": end})
            assert availability(c, months, q) == state
            assert partition(c, q)[1]["district_total"] == total
        for start, end, total in [("2025-10-14", "2025-10-15", 0), ("2025-10-15", "2025-10-16", 4)]:
            q = AreaWindow(borough="BRONX", district=201, start=start, end=end)
            assert partition(c, q)[1]["district_total"] == total
        sql("UPDATE service_requests SET position=NULL WHERE request_id=1")
        with pytest.raises(HTTPException, match="spatial_edition_unavailable"):
            edition(c)


@pytest.mark.anyio
async def test_timeout_and_disconnect(scratch_db: str, monkeypatch: pytest.MonkeyPatch) -> None:
    # Real checked reader with just the minimum readiness schema in a guarded scratch database.
    with project_connection(scratch_db) as c, c.begin():
        c.exec_driver_sql("""CREATE TABLE public.alembic_version(version_num text);
          INSERT INTO public.alembic_version VALUES ('0001_nyc311_snapshot');
          CREATE TABLE data_sources(source_key text);
          INSERT INTO data_sources VALUES('nyc-open-data:erm2-nwe9');
          CREATE TABLE service_requests(id int); CREATE TABLE agencies(id int);
          CREATE TABLE categories(id int)""")
    url = reader.database_url().set(database=scratch_db)
    monkeypatch.setattr(reader, "database_url", lambda: url)
    pool = reader.create_pool()
    db = reader.Reader(pool)
    started = Event()

    class Drop:
        async def is_disconnected(self) -> bool:
            return started.is_set()

    def slow(c: Any) -> dict:
        started.set()
        c.exec_driver_sql("SELECT pg_sleep(10)")
        return {}

    try:
        with pytest.raises(HTTPException, match="client_disconnected"):
            await asyncio.wait_for(read(Drop(), db, slow), timeout=3)
        with pytest.raises(reader.QueryTimeout), db.snapshot() as c:
            assert c.exec_driver_sql("SHOW statement_timeout").scalar_one() == "5s"
            c.exec_driver_sql("SELECT pg_sleep(6)")
        with db.snapshot() as c:
            assert c.exec_driver_sql("SELECT 1").scalar_one() == 1
    finally:
        pool.dispose()
