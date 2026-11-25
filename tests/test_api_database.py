"""Real SQL and HTTP, synthetic observations in a fresh guarded DB only."""

import os
from typing import Any

import httpx
import pytest
from alembic import command
from alembic.config import Config

from backend.app.db import reader
from backend.app.db.config import database_url
from backend.app.db.migration_target import ROOT, project_connection
from backend.app.main import app
from backend.app.schemas.query import Window
from backend.app.services.queries import radius_first_page
from benchmarks.query_contracts import contracts_by_name

pytestmark = [
    pytest.mark.integration,
    pytest.mark.anyio,
    pytest.mark.skipif(os.getenv("NYC311_TEST_DB") != "1", reason="requires project Compose db"),
]
WINDOW = {"start": "2025-01-01", "end": "2025-02-01"}


@pytest.fixture
def api_target(scratch_db: str, monkeypatch: pytest.MonkeyPatch) -> None:
    # Change only dbname in the TEST process; keep the real pool, role, port,
    # Docker preflight, cluster identity check, timeouts and read-only settings.
    url = database_url().set(database=scratch_db)
    monkeypatch.setattr(reader, "database_url", lambda: url)


def migrate(name: str) -> None:
    cfg = Config(ROOT / "alembic.ini")
    cfg.attributes["test_database"] = name
    command.upgrade(cfg, "head")


def seed(name: str) -> None:
    with project_connection(name) as conn, conn.begin():
        conn.exec_driver_sql("INSERT INTO agencies SELECT source_id,'A', NULL FROM data_sources")
        conn.exec_driver_sql("INSERT INTO categories(category_label) VALUES ('Test Label')")
        conn.exec_driver_sql("""
            INSERT INTO service_requests (source_id, external_request_id, agency_code, category_id,
                created_at, closed_at, status, administrative_area, community_board,
                submission_channel, source_observed_at, mapping_version, position)
            SELECT source_id, lpad(i::text,3,'0'), CASE WHEN i<>5 THEN 'A' END,
                CASE WHEN i<>5 THEN category_id END, created, created + delta::interval, status,
                CASE WHEN i=5 THEN NULL ELSE 'Unspecified' END, 'Test board',
                CASE WHEN i=5 THEN NULL ELSE 'UNKNOWN' END, '2025-03-01T05:00Z','synthetic',
                CASE WHEN i IN (1,2) THEN 'SRID=4326;POINT(1 1.0001)'::geography END
            FROM data_sources CROSS JOIN categories CROSS JOIN (VALUES
                (1,'Closed','0 hours'),(2,'Closed','2 hours'),(3,'Closed',NULL),
                (4,'Closed','-1 hour'),(5,'Open',NULL),(6,NULL,'2 hours'),
                (7,'Open',NULL),(8,'Open',NULL),(9,'Closed','400 days')
            ) v(i,status,delta) CROSS JOIN LATERAL (SELECT CASE i
                WHEN 7 THEN '2025-02-01'::timestamp WHEN 8 THEN NULL
                ELSE '2025-01-01 01:30:00.123456'::timestamp END AS created) t
            """)


async def test_readiness_empty_and_pool_cleanup(api: httpx.AsyncClient, scratch_db: str) -> None:
    missing = await api.get("ready")
    assert missing.status_code == 503
    assert missing.json() == {
        "database": "reachable",
        "schema_state": "unavailable",
        "dataset": "unknown",
    }
    assert (await api.get("dataset")).json() == {"detail": "schema_unavailable"}
    migrate(scratch_db)
    assert (await api.get("ready")).json()["dataset"] == "empty"
    metadata = (await api.get("dataset")).json()
    assert metadata["accepted_count"] == 0 and metadata["min_created_at"] is None
    assert metadata["latest_ingested_at"] is None
    assert (await api.get("requests", params=WINDOW)).json() == {"items": [], "next_cursor": None}
    for route in ("agencies", "categories"):
        assert (await api.get(route)).json() == {"items": [], "next_after": None}
    for route in ("agency-category", "boroughs", "closure-duration", "monthly-volume"):
        assert (await api.get(f"analytics/{route}", params=WINDOW)).json()["items"] == []
    assert (await api.get("requests/1")).status_code == 404
    with pytest.raises(reader.DatabaseUnavailable), app.state.reader.snapshot() as conn:
        assert conn.exec_driver_sql("SHOW transaction_read_only").scalar() == "on"
        assert conn.exec_driver_sql("SHOW statement_timeout").scalar() == "5s"
        conn.exec_driver_sql("DELETE FROM service_requests")
    # The failed write did not poison a pooled connection.
    assert (await api.get("ready")).status_code == 200
    with project_connection(scratch_db) as conn, conn.begin():
        conn.exec_driver_sql(
            "INSERT INTO data_sources(source_key,dataset_url) VALUES ('test','urn:test')"
        )
    assert (await api.get("requests", params=WINDOW)).status_code == 503


async def test_search_detail_paging_and_privacy(api: httpx.AsyncClient, scratch_db: str) -> None:
    migrate(scratch_db)
    seed(scratch_db)
    assert (await api.get("ready")).json()["dataset"] == "loaded"
    metadata = (await api.get("dataset")).json()
    assert metadata["accepted_count"] == 9
    assert metadata["latest_observed_at"] == "2025-03-01T05:00:00Z"
    assert metadata["radius_search"] == "unavailable_pending_crs_and_disclosure"
    assert (await api.get("radius-search")).status_code == 404
    assert (await api.get("agencies")).json()["items"] == [
        {"agency_code": "A", "display_name": None}
    ]
    assert (await api.get("categories")).json()["items"] == [{"category_label": "Test Label"}]
    filters = dict(
        agency_code="A",
        category_label="Test Label",
        status="Closed",
        borough="Unspecified",
        channel="UNKNOWN",
    )
    first = (await api.get("requests", params={**WINDOW, **filters, "limit": 100})).json()
    assert [r["external_request_id"] for r in first["items"]] == ["009", "004", "003", "002", "001"]
    for key in filters:
        assert (await api.get("requests", params={**WINDOW, **filters, key: "no match"})).json()[
            "items"
        ] == []
    assert first["next_cursor"] is None
    page: dict[str, Any] = {**WINDOW, "limit": 2}
    seen = []
    while True:
        result = (await api.get("requests", params=page)).json()
        seen.extend(r["external_request_id"] for r in result["items"])
        token = result["next_cursor"]
        if token is None:
            break
        assert len(seen) < 8
        page["cursor"] = token
        for change in (
            {"agency_code": "A"},
            {"limit": 1},
            {"end": "2025-01-20"},
            {"cursor": token[:-3]},
        ):
            assert (await api.get("requests", params={**page, **change})).status_code == 422
    assert seen == ["009", "006", "005", "004", "003", "002", "001"]
    no_code = (await api.get("requests", params={**WINDOW, "status": "Open"})).json()["items"][0]
    assert no_code["agency_code"] is no_code["category_label"] is no_code["closed_at"] is None
    assert no_code["created_at"] == "2025-01-01T01:30:00.123456"
    detail = (await api.get("requests/" + no_code["request_id"])).json()
    assert {k: detail[k] for k in no_code} == no_code
    assert detail.keys() - no_code.keys() == {
        "reported_agency_name",
        "resolution_action_updated_at",
    }
    assert not {"position", "address", "longitude", "latitude", "distance_metres"} & detail.keys()


async def test_query_contract_equivalence(api: httpx.AsyncClient, scratch_db: str) -> None:
    migrate(scratch_db)
    seed(scratch_db)
    contracts = contracts_by_name()
    for route, name, extra in (
        ("requests", "q1_request_search", {}),
        ("analytics/agency-category", "q2_agency_category_counts", {}),
        ("analytics/closure-duration", "q3_median_close_time", {}),
        (
            "analytics/boroughs",
            "q4_borough_counts",
            {"borough": "Unspecified", "category_label": "Test Label"},
        ),
        ("analytics/monthly-volume", "q6_monthly_volume", {}),
    ):
        data = (await api.get(route, params={**WINDOW, **extra})).json()
        contract = contracts[name]
        with app.state.reader.snapshot() as conn:
            rows = (
                conn.exec_driver_sql(contract.sql, {**contract.parameters, **WINDOW, **extra})
                .mappings()
                .all()
            )
        assert len(rows) == len(data["items"])
        for raw, item in zip(rows, data["items"], strict=True):
            for k, v in raw.items():
                expected = (
                    str(v) if k == "request_id" else v.isoformat() if hasattr(v, "isoformat") else v
                )
                assert item[k] == expected
        if name.startswith("q2"):
            assert [
                (r["agency_code"], r["category_label"], r["request_count"]) for r in data["items"]
            ] == [("A", "Test Label", 6), (None, None, 1)]
        if name.startswith("q3"):
            assert data["duration_basis"] == "source_wall_clock_hours"
            eligible, unresolved = data["items"]
            assert eligible == {
                "category_label": "Test Label",
                "all_requests": 6,
                "closed_requests": 5,
                "eligible_requests": 3,
                "closed_missing_date": 1,
                "closed_negative_duration": 1,
                "other_or_missing_status": 1,
                "closed_over_365_days": 1,
                "median_close_hours": 2.0,
            }
            assert unresolved["eligible_requests"] == 0 and unresolved["median_close_hours"] is None
        if name.startswith("q4"):
            assert data["items"] == [
                {
                    "administrative_area": "Unspecified",
                    "reported_board": "Test board",
                    "request_count": 6,
                }
            ]
        if name.startswith("q6"):
            assert data["items"] == [
                {"month": "2025-01-01T00:00:00", "request_count": 7, "partial_window": False}
            ]
    with app.state.reader.snapshot() as conn:
        window = Window(**WINDOW)
        assert radius_first_page(conn, window, 1.0, 1.0, 10.0) == []
        result = radius_first_page(conn, window, 1.0, 1.0, 20.0)
        assert [r["external_request_id"] for r in result] == ["001", "002"]
        assert 11 < result[0]["distance_metres"] == result[1]["distance_metres"] < 12
        q5 = contracts["q5_radius_search"]
        after = {
            **q5.parameters,
            **WINDOW,
            "longitude": 1.0,
            "latitude": 1.0,
            "radius_metres": 20.0,
            "last_distance": result[0]["distance_metres"],
            "last_id": result[0]["request_id"],
        }
        assert conn.exec_driver_sql(q5.sql, after).mappings().all() == result[1:]


async def test_atlas_partition_and_disclosure(api: httpx.AsyncClient, scratch_db: str) -> None:
    migrate(scratch_db)
    seed(scratch_db)
    with project_connection(scratch_db) as conn, conn.begin():
        conn.exec_driver_sql("""UPDATE service_requests SET administrative_area = CASE
            WHEN external_request_id='002' THEN 'QUEENS' ELSE 'BRONX' END,
            community_board=CASE WHEN external_request_id='001' THEN 'Unspecified' ELSE '01 BRONX'
            END, category_detail=CASE WHEN external_request_id='003' THEN 'Loud Talking'
            WHEN external_request_id='004' THEN 'not a reviewed descriptor' END""")
    p = {**WINDOW, "borough": "BRONX", "district": 201}
    assert (await api.get("dataset")).json()["coverage"]["status"] == "unverified"
    assert (await api.get("atlas/summary", params={**p, "borough": "QUEENS"})).status_code == 422
    summary = (await api.get("atlas/summary", params=p)).json()
    assert summary == dict(
        count=5,
        closed=3,
        missing_close=1,
        negative=1,
        other_status=2,
        eligible=1,
        over_year=1,
        hours=9600,
        closed_percent=60,
    )
    rs = (await api.get("atlas/regions", params={**WINDOW, "borough": "BRONX"})).json()
    assert rs["total"]["count"] == 6
    assert {r["district"]: r["count"] for r in rs["items"]} == {None: 1, 201: 5}
    for view in ("problems", "agencies", "areas", "trends", "cross-tabulation"):
        rows = (await api.get("atlas/groups/" + view, params=p)).json()["items"]
        assert sum(r["count"] for r in rows) == 5
    for view, expected_day in [("daily", "2025-01-01"), ("weekly", "2024-12-30")]:
        response = await api.get(
            "atlas/groups/" + view, params={**p, "category_label": "Test Label"}
        )
        assert response.status_code == 200
        assert response.json()["items"] == [
            dict(label=expected_day, secondary=None, count=4, district=None)
        ]
    matrix = (await api.get("atlas/groups/borough-cross", params=WINDOW)).json()["items"]
    assert {(r["label"], r["secondary"]): r["count"] for r in matrix} == {
        ("BRONX", "Test Label"): 5,
        ("BRONX", None): 1,
        ("QUEENS", "Test Label"): 1,
    }
    facet = (await api.get("atlas/facets", params={**p, "status": "Open"})).json()["items"]
    assert len(facet) == 1 and facet[0]["count"] == 1 and facet[0]["label"] is None
    zero = (await api.get("atlas/summary", params={**p, "category_label": "absent"})).json()
    assert zero["count"] == 0 and zero["hours"] is None and zero["closed_percent"] is None
    rows = (await api.get("requests", params=p)).json()["items"]
    assert {r["district"] for r in rows} == {201}
    by = {r["external_request_id"]: r for r in rows}
    assert by["003"]["problem_detail"] == "Loud Talking" and not by["003"]["detail_withheld"]
    assert by["004"]["problem_detail"] is None and by["004"]["detail_withheld"]
    assert by["005"]["problem_detail"] is None and not by["005"]["detail_withheld"]


async def test_report_budget_and_dictionary_continuation(
    api: httpx.AsyncClient, scratch_db: str
) -> None:
    migrate(scratch_db)
    with project_connection(scratch_db) as conn, conn.begin():
        conn.exec_driver_sql(
            "INSERT INTO categories(category_label) "
            "SELECT 'test-' || i FROM generate_series(1,501) AS i"
        )
        conn.exec_driver_sql("""INSERT INTO service_requests(source_id,external_request_id,
            category_id,created_at,mapping_version,source_observed_at)
            SELECT source_id,category_label,category_id,'2025-01-15','synthetic',now()
            FROM categories CROSS JOIN data_sources""")
    report = (await api.get("analytics/agency-category", params=WINDOW)).json()
    assert report["truncated"] and len(report["items"]) == 500
    first = (await api.get("categories", params={"limit": 1})).json()
    assert first == {"items": [{"category_label": "test-1"}], "next_after": "test-1"}
    second = (await api.get("categories", params={"limit": 1, "after": first["next_after"]})).json()
    assert second["items"] == [{"category_label": "test-10"}]
    months = (
        await api.get("analytics/monthly-volume", params={**WINDOW, "end": "2025-01-20"})
    ).json()
    assert months["items"][0]["partial_window"] is True
