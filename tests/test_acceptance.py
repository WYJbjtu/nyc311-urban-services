"""Failure injection is restricted to the project's guarded disposable database fixture."""

import json
import subprocess
import sys
from datetime import datetime
from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config
from test_capture import body, source

from backend.app.db.migration_target import ROOT, project_connection
from etl import fetch_nyc311 as fetch
from etl.load_raw import DDL, land
from etl.run_dq import report
from etl.run_etl import ingest

pytestmark = pytest.mark.integration


def capture(
    root: Path, rows: list[dict], instant: int, mp: pytest.MonkeyPatch, clock: str = "created_date"
) -> Path:
    answers = iter([f"n\n{len(rows)}\n".encode(), body(rows)])
    mp.setattr(fetch, "request", lambda q: next(answers))
    a, b = (
        ("2025-01-01", "2025-02-01")
        if clock == "created_date"
        else ("2025-01-01T00:00:00Z", "2025-02-01T00:00:00Z")
    )
    m = fetch.acquire(root, fetch.spec(a, b, clock, 5000, 500))
    m["pages"][0]["observed_at"] = f"2025-02-{instant:02}T00:00:00+00:00"
    fetch.atomic(root / "manifest.json", fetch.canonical(m))
    return root


def test_raw_failure_and_restart(
    scratch_db: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    migrate(scratch_db)
    root = capture(tmp_path / "raw", [source("001"), source("002")], 1, monkeypatch)
    with project_connection(scratch_db) as c:
        with c.begin():
            c.exec_driver_sql(DDL)
            c.exec_driver_sql("ALTER TABLE etl_v2.raw_rows ADD CHECK(line<1)")
        with pytest.raises(RuntimeError, match="raw page rolled back"):
            land(c, root)
        with c.begin():
            assert c.exec_driver_sql("SELECT count(*) FROM etl_v2.parts").scalar_one() == 0
            assert c.exec_driver_sql("SELECT count(*) FROM etl_v2.raw_rows").scalar_one() == 0
            c.exec_driver_sql("ALTER TABLE etl_v2.raw_rows DROP CONSTRAINT raw_rows_line_check")
        (root / "page-0000.csv").touch()
        ingest(c, root)
        assert report(c, root)["actions"] == {"insert": 2}
        with c.begin():
            assert (
                c.exec_driver_sql(
                    "SELECT DISTINCT source_observed_at::date::text FROM service_requests"
                ).scalar_one()
                == "2025-02-01"
            )
            c.exec_driver_sql("UPDATE etl_v2.decisions SET action='duplicate'")
        assert "unreconciled_duplicate" in report(c, root)["errors"]


def migrate(db: str) -> None:
    cfg = Config(ROOT / "alembic.ini")
    cfg.attributes["test_database"] = db
    command.upgrade(cfg, "head")


def test_precedence_and_reconciliation(
    scratch_db: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    migrate(scratch_db)
    base = source(
        "001",
        "10",
        closed_date="2025-01-11T00:00:00",
        agency="A",
        longitude="1",
        latitude="1",
        location="POINT (1 1)",
        portal_updated_at="2025-01-05T00:00:00Z",
    )
    correction = {
        **base,
        "created_date": "2024-12-31T01:00:00",
        "closed_date": "",
        "portal_updated_at": "2025-01-06T00:00:00Z",
    }
    with project_connection(scratch_db) as c:

        def run(name: str, rows: list[dict], obs: int, clock: str = "created_date") -> dict:
            root = capture(tmp_path / name, rows, obs, monkeypatch, clock)
            ingest(c, root)
            dq = report(c, root)
            assert dq["status"] == "passed"
            return dq["actions"]

        assert run("first", [base, base], 2) == {"insert": 1, "duplicate": 1}

        def stored() -> tuple:
            with c.begin():
                return tuple(
                    c.exec_driver_sql(
                        "SELECT request_id, ingested_at, closed_at,position IS NOT NULL,created_at "
                        "FROM service_requests"
                    ).one()
                )

        first = stored()
        ingest(c, tmp_path / "first")
        assert stored() == first
        assert run("equal", [base], 2) == {"replay": 1} and stored() == first
        assert (
            run("different", [{**base, "status": "different"}], 2) == {"conflict": 1}
            and stored() == first
        )
        assert run("twins", [base, {**base, "status": "x"}], 3) == {"conflict": 2}
        assert run("old", [base], 1) == {"stale": 1}
        for i, update in enumerate(
            [{"closed_date": "bad"}, {"longitude": "bad"}, {"location": "POINT (1 2)"}]
        ):
            assert (
                run(f"invalid{i}", [{**base, **update}], 4) == {"reject": 1} and stored() == first
            )
        for i, update in enumerate(
            [
                {"portal_updated_at": ""},
                {"portal_updated_at": "2025-01-02T00:00:00Z"},
                {"agency": "B"},
            ]
        ):
            assert run(f"portal{i}", [{**base, **update}], 5) == {"hold": 1} and stored() == first
        assert run("refresh", [correction], 6, ":updated_at") == {"update": 1}
        changed = stored()
        assert (
            changed[0] == first[0]
            and changed[1] > first[1]
            and changed[2] is None
            and changed[4] == datetime(2024, 12, 31, 1)
        )
        assert run("delayed", [base], 4) == {"stale": 1} and stored() == changed


@pytest.mark.parametrize(
    ("table", "rule"),
    [
        ("agencies", "agency_code <> 'FAIL'"),
        ("service_requests", "external_request_id <> '001'"),
        ("etl_v2.parts", "NOT accepted"),
    ],
)
def test_failure_and_retry(
    scratch_db: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, table: str, rule: str
) -> None:
    migrate(scratch_db)
    root = capture(
        tmp_path / "original",
        [source("001", agency="FAIL", complaint_type="Exact", descriptor="two\nlines")],
        1,
        monkeypatch,
    )
    with project_connection(scratch_db) as c:
        land(c, root)
        land(c, root)
        with c.begin():
            c.exec_driver_sql(f"ALTER TABLE {table} ADD CONSTRAINT injected CHECK ({rule})")
        with pytest.raises(RuntimeError, match="rolled back"):
            ingest(c, root)
        with c.begin():
            for t in ("agencies", "categories", "service_requests", "etl_v2.decisions"):
                assert c.exec_driver_sql("SELECT count(*) FROM " + t).scalar_one() == 0
            assert c.exec_driver_sql("SELECT count(*) FROM etl_v2.failures").scalar_one() == 1
            assert not c.exec_driver_sql("SELECT accepted FROM etl_v2.parts").scalar_one()
            c.exec_driver_sql(f"ALTER TABLE {table} DROP CONSTRAINT injected")
        assert report(c, root)["status"] == "failed"
        # Actual process entry, only the guarded disposable target substituted.
        program = (
            "from etl import run_dq as d;"
            "from backend.app.db.migration_target import project_connection as p;"
            "import sys;name=sys.argv.pop(1);d.target=lambda:p(name);d.main()"
        )
        proc = subprocess.run(
            [sys.executable, "-c", program, scratch_db, "--dir", str(root)], capture_output=True
        )
        assert proc.returncode == 1 and "part_checkpoint" in json.loads(proc.stdout)["errors"]
        ingest(c, root)
        assert report(c, root)["actions"] == {"insert": 1}
        part = root / "page-0000.csv"
        part.write_bytes(part.read_bytes().replace(b"FAIL", b"NEW!"))
        with pytest.raises(ValueError, match="integrity"):
            land(c, root)
