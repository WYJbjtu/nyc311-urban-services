"""Regression gates for count-only planning, durable acquisition budget and nested sampling."""

import sqlite3
from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config

from backend.app.db.migration_target import ROOT, project_connection
from benchmarks.compare_layouts import cohort
from etl import fetch_nyc311
from etl.acquisition_budget import LIMIT, initialize, reserve
from etl.fingerprint import ordered_digest
from etl.plan_months import MONTHS, choose


def test_plan_never_uses_partial_months() -> None:
    counts = dict.fromkeys(MONTHS[:-1], 300_000)
    assert choose(counts) == ("2025-01-01", "2025-11-01", 3_000_000)
    with pytest.raises(ValueError, match="incomplete"):
        choose({MONTHS[0]: 1})
    with pytest.raises(ValueError, match="no complete"):
        choose(dict.fromkeys(counts, LIMIT + 1))


def test_charge_before_retry_or_restart(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    ledger = tmp_path / "ledger.sqlite3"
    with pytest.raises(sqlite3.OperationalError):
        reserve(1, ledger)
    initialize(ledger)
    with pytest.raises(FileExistsError):
        initialize(ledger)
    reserve(LIMIT - 2, ledger)
    calls = []

    def failure(*args: object, **kw: object) -> None:
        calls.append(1)
        raise TimeoutError

    monkeypatch.setattr(fetch_nyc311, "reserve", lambda n: reserve(n, ledger))
    monkeypatch.setattr(fetch_nyc311.urllib.request, "urlopen", failure)
    monkeypatch.setattr(fetch_nyc311.time, "sleep", lambda _: None)
    with pytest.raises(ValueError, match="exhausted"):
        fetch_nyc311.request({"$select": fetch_nyc311.SELECT, "$limit": "2"})
    assert len(calls) == 1
    with pytest.raises(ValueError, match="exhausted"):
        reserve(1, ledger)


def test_streamed_fingerprint_and_nested_hash(scratch_db: str) -> None:
    cfg = Config(ROOT / "alembic.ini")
    cfg.attributes["test_database"] = scratch_db
    command.upgrade(cfg, "head")
    with project_connection(scratch_db) as c, c.begin():
        assert ordered_digest(c, "public.service_requests") is None
        c.exec_driver_sql("""INSERT INTO service_requests(source_id,external_request_id,created_at,
            source_observed_at,mapping_version) SELECT source_id, 'synthetic-' || i,
            '2025-01-01'::timestamp + i*interval '1 hour',now(),'test' FROM data_sources,
            generate_series(1,1120) i""")
        legacy = c.exec_driver_sql(
            "SELECT md5(string_agg(md5(row_to_json(r)::text),'' ORDER BY request_id)) "
            "FROM service_requests r"
        ).scalar_one()
        assert ordered_digest(c, "public.service_requests") == legacy
        small = set()
        results = []
        for n in [11, 50, 11]:
            savepoint = c.begin_nested()
            info = cohort(c, "2025-01-01", "2025-03-01", n, "cityquery-hash-v1")
            ids = set(c.exec_driver_sql("SELECT request_id FROM pg_temp.cohort").scalars())
            assert len(ids) == n
            if n == 11:
                small = ids
            else:
                assert small < ids
            results.append(info["snapshot_digest"])
            savepoint.rollback()
        assert results[0] == results[-1] and results[1] != results[0]
