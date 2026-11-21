"""Opt-in migration cycle; all test DDL/data live in a newly created, disposable DB."""

import os
from collections.abc import Iterator
from dataclasses import replace
from datetime import UTC, datetime
from uuid import uuid4

import pytest
import sqlalchemy as sa
from alembic import command
from alembic.config import Config
from psycopg import errors
from sqlalchemy.orm import Session

from backend.app.db.migration_target import ROOT, project_connection
from backend.app.db.models import ServiceRequest
from benchmarks.compare_layouts import compare
from benchmarks.query_contracts import contracts_by_name

pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(os.getenv("NYC311_TEST_DB") != "1", reason="requires project Compose db"),
]


@pytest.fixture
def scratch_db() -> Iterator[str]:
    name = "nyc311_m1_test_" + uuid4().hex
    with project_connection() as admin:
        admin.execution_options(isolation_level="AUTOCOMMIT")
        # No IF NOT EXISTS: never adopt (or later drop) a pre-existing DB.
        admin.exec_driver_sql(f'CREATE DATABASE "{name}" TEMPLATE template0')
        try:
            with project_connection(name) as conn, conn.begin():
                conn.exec_driver_sql("CREATE EXTENSION postgis")
            yield name
        finally:
            # Not FORCE: never terminate someone else's sessions.
            admin.exec_driver_sql(f'DROP DATABASE "{name}"')


def assert_rejected(conn: sa.Connection, sql: str, error: type[Exception]) -> None:
    with pytest.raises(sa.exc.DBAPIError) as exc, conn.begin_nested():
        conn.exec_driver_sql(sql)
    assert isinstance(exc.value.orig, error)


def check_snapshot(conn: sa.Connection) -> None:
    source = conn.exec_driver_sql("SELECT source_id FROM data_sources").scalar_one()
    alt = conn.exec_driver_sql(
        "INSERT INTO data_sources(source_key,dataset_url) VALUES ('test-feed','urn:test') "
        "RETURNING source_id"
    ).scalar_one()
    conn.exec_driver_sql(f"INSERT INTO agencies(source_id,agency_code) VALUES ({source},'A')")
    conn.exec_driver_sql("INSERT INTO categories(category_label) VALUES ('Noise'),('noise')")
    assert_rejected(
        conn, "INSERT INTO categories(category_label) VALUES ('Noise')", errors.UniqueViolation
    )
    assert_rejected(
        conn, "INSERT INTO categories(category_label) VALUES (E' \\t')", errors.CheckViolation
    )
    assert_rejected(
        conn, f"INSERT INTO agencies VALUES ({source},'A',NULL)", errors.UniqueViolation
    )
    fact = (
        "INSERT INTO service_requests"
        "(source_id,external_request_id,mapping_version,source_observed_at)"
    )
    values = f" VALUES ({source},'001','v1','2021-11-07T10:00Z')"
    rid = conn.exec_driver_sql(fact + values + " RETURNING request_id").scalar_one()
    assert_rejected(conn, fact + values, errors.UniqueViolation)
    assert_rejected(conn, "UPDATE service_requests SET request_id=42", errors.GeneratedAlways)
    assert_rejected(conn, fact + f" VALUES ({source},' ','v1',now())", errors.CheckViolation)
    assert_rejected(conn, fact + f" VALUES ({source},NULL,'v1',now())", errors.NotNullViolation)
    assert_rejected(conn, fact + " VALUES (-1,'x','v1',now())", errors.ForeignKeyViolation)
    # The same external key from another test feed is distinct, even with no agency code.
    conn.exec_driver_sql(fact + f" VALUES ({alt},'001','v1',now())")
    conn.exec_driver_sql(
        f"UPDATE service_requests SET reported_agency_name='Unit' WHERE source_id={alt}"
    )
    assert_rejected(
        conn,
        f"UPDATE service_requests SET agency_code='A' WHERE source_id={alt}",
        errors.ForeignKeyViolation,
    )
    assert_rejected(conn, "UPDATE service_requests SET category_id=-1", errors.ForeignKeyViolation)
    conn.exec_driver_sql(f"UPDATE service_requests SET agency_code='A' WHERE source_id={source}")
    assert_rejected(conn, "DELETE FROM agencies", errors.ForeignKeyViolation)
    conn.exec_driver_sql(
        "INSERT INTO service_requests(source_id,external_request_id,agency_code,"
        "reported_agency_name,source_observed_at,mapping_version) "
        f"VALUES ({source},'002','A','Office 2',now(),'v1')"
    )

    # A wall-time reversal and a Closed report without a date are both representable.
    conn.exec_driver_sql(f"""UPDATE service_requests SET reported_agency_name='Office 1',
        created_at='2021-11-07 01:45',closed_at='2021-11-07 01:15', postal_code='00101',
        position='SRID=4326;POINT(-74 40.75)' WHERE request_id={rid}""")
    assert (
        conn.exec_driver_sql(
            "SELECT count(DISTINCT reported_agency_name) FROM service_requests "
            "WHERE agency_code='A'"
        ).scalar_one()
        == 2
    )
    update = (
        fact + " VALUES (%(source)s,'001','v1',%(observed)s) "
        "ON CONFLICT (source_id,external_request_id) DO UPDATE SET status='Closed', "
        "closed_at=NULL, ingested_at=now(), source_observed_at=EXCLUDED.source_observed_at "
        "WHERE EXCLUDED.source_observed_at > service_requests.source_observed_at "
        "RETURNING request_id"
    )
    for observation in ("2021-11-07T09:00Z", "2021-11-07T10:00Z"):
        assert (
            conn.exec_driver_sql(update, {"source": source, "observed": observation}).first()
            is None
        )
    assert (
        conn.exec_driver_sql(
            update, {"source": source, "observed": "2021-11-07T12:00+01:00"}
        ).scalar_one()
        == rid
    )
    with Session(conn) as session:
        request = session.get(ServiceRequest, rid)
        assert (
            request is not None
            and request.external_request_id == "001"
            and request.postal_code == "00101"
        )
        assert request.created_at == datetime(2021, 11, 7, 1, 45) and request.closed_at is None
        assert request.source_observed_at == datetime(2021, 11, 7, 11, tzinfo=UTC)
        assert request.ingested_at.tzinfo is not None and request.status == "Closed"
        assert request.position is not None and request.position.srid == 4326


def check_spatial(conn: sa.Connection) -> None:
    p = "ST_SetSRID(ST_MakePoint(-74.001,40.75),4326)::geography"
    radius = (
        "SELECT request_id FROM service_requests WHERE position IS NOT NULL "
        f"AND ST_DWithin(position,{p},100)"
    )
    assert len(conn.exec_driver_sql(radius).all()) == 1
    meters = conn.exec_driver_sql(
        f"SELECT ST_Distance(position,{p}) FROM service_requests WHERE position IS NOT NULL"
    ).scalar_one()
    assert 80 < meters < 90
    assert_rejected(
        conn,
        "UPDATE service_requests SET position='SRID=4326;LINESTRING(-74 40,-73 41)'",
        errors.InvalidParameterValue,
    )
    # Prove index eligibility, not speed/selectivity on a tiny synthetic fixture.
    conn.exec_driver_sql("SET LOCAL enable_seqscan = off")
    assert "ix_requests_position" in "\n".join(conn.exec_driver_sql("EXPLAIN " + radius).scalars())
    assert "ix_requests_created_page" in "\n".join(
        conn.exec_driver_sql(
            "EXPLAIN SELECT request_id FROM service_requests WHERE created_at IS NOT NULL "
            "ORDER BY created_at DESC,request_id DESC LIMIT 1"
        ).scalars()
    )


def test_migration_cycle(scratch_db: str) -> None:
    cfg = Config(ROOT / "alembic.ini")
    cfg.attributes["test_database"] = scratch_db
    command.upgrade(cfg, "head")
    command.upgrade(cfg, "head")  # No second seed/DDL.
    command.check(cfg)  # Compare the actual database against ORM metadata.
    with project_connection(scratch_db) as conn, conn.begin():
        assert (
            conn.exec_driver_sql("SELECT version_num FROM alembic_version").scalar_one()
            == "0001_nyc311_snapshot"
        )
        check_snapshot(conn)
        check_spatial(conn)
    command.downgrade(cfg, "base")
    with project_connection(scratch_db) as conn:
        assert set(sa.inspect(conn).get_table_names()) == {"alembic_version", "spatial_ref_sys"}
        assert conn.exec_driver_sql("SELECT postgis_lib_version()").scalar_one().startswith("3.7.")
    command.upgrade(cfg, "head")
    with project_connection(scratch_db) as conn:
        assert (
            conn.exec_driver_sql("SELECT source_key FROM data_sources").scalar_one()
            == "nyc-open-data:erm2-nwe9"
        )
        assert conn.exec_driver_sql("SELECT count(*) FROM service_requests").scalar_one() == 0


def test_member3_query_and_layout_comparison(scratch_db: str) -> None:
    cfg = Config(ROOT / "alembic.ini")
    cfg.attributes["test_database"] = scratch_db
    command.upgrade(cfg, "head")
    with project_connection(scratch_db) as conn, conn.begin():
        conn.exec_driver_sql("""
            INSERT INTO agencies (source_id, agency_code)
            SELECT source_id, 'A' FROM data_sources
            """)
        conn.exec_driver_sql("INSERT INTO categories(category_label) VALUES ('Noise')")
        conn.exec_driver_sql("""
            INSERT INTO service_requests (
                source_id, external_request_id, agency_code, category_id, created_at, closed_at,
                status, administrative_area, community_board, position,
                source_observed_at, mapping_version
            )
            SELECT s.source_id, sample.id, sample.agency, c.category_id,
                   '2025-01-01 12:00', sample.closed_at::timestamp, sample.status,
                   'QUEENS', '01 QUEENS', 'SRID=4326;POINT(-74 40.75)', now(), 'fixture'
            FROM data_sources s CROSS JOIN categories c CROSS JOIN (VALUES
                ('001', 'A', '2025-01-01 12:00', 'Closed'),
                ('002', NULL, NULL, 'Closed'),
                ('003', 'A', '2025-01-01 11:00', 'Closed'),
                ('004', 'A', '2025-01-02 12:00', 'Open')
            ) AS sample(id, agency, closed_at, status)
            """)
        contracts = contracts_by_name()
        q1 = contracts["q1_request_search"]
        q1 = replace(q1, parameters={**q1.parameters, "limit": 2})
        first = conn.exec_driver_sql(q1.sql, q1.parameters).mappings().all()
        second = (
            conn.exec_driver_sql(
                q1.sql,
                {
                    **q1.parameters,
                    "last_time": first[-1]["created_at"],
                    "last_id": first[-1]["request_id"],
                },
            )
            .mappings()
            .all()
        )
        assert len(first) == len(second) == 2
        assert {r["request_id"] for r in first}.isdisjoint(r["request_id"] for r in second)
        q3 = contracts["q3_median_close_time"]
        close = conn.exec_driver_sql(q3.sql, q3.parameters).mappings().one()
        assert close["median_close_hours"] == 0
        assert close["eligible_requests"] == close["closed_missing_date"] == 1
        assert close["closed_negative_duration"] == close["other_or_missing_status"] == 1
        report = compare(conn, [2, 4], "2025-01-01", "2025-02-01", "A", 1, (-74, 40.75, 100))
        for size in (2, 4):
            tier = report["tiers"][size]
            assert tier["cohort"]["rows"] == size
            assert tier["radius_status"] == "measured"
            assert tier["baseline"]["queries"]["q5_radius_search"]["matching_result_rows"] == size
            assert (
                tier["candidate"]["storage"]["normalized"]["index_bytes"]
                > (tier["baseline"]["storage"]["normalized"]["index_bytes"])
            )
        assert (
            conn.exec_driver_sql("SELECT count(*) FROM public.service_requests").scalar_one() == 4
        )
        assert (
            conn.exec_driver_sql("SELECT to_regclass('pg_temp.service_requests')").scalar() is None
        )
