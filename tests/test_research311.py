"""Synthetic, offline checks. Never provision or write a PostgreSQL database."""

import csv
import fcntl
import io
import json
from pathlib import Path

import duckdb
import httpx
import pytest
import sqlalchemy as sa

from backend.app.db import edition, research
from backend.app.db.reader import QueryTimeout, SchemaUnavailable
from etl.fetch_nyc311 import FIELDS
from scripts import build311, capture311, refresh311, research_data

JAN = "2025-01-01T00:00:00.000"
FEB = "2025-02-01T00:00:00"
AT = "2026-10-01T05:20:30.000Z"
UPDATED = "2026-11-10T05:20:30.000Z"


def page(*ids: int, updated: str = AT, status: str = "Open") -> bytes:
    f = io.StringIO()
    writer = csv.DictWriter(f, fieldnames=FIELDS, lineterminator="\n")
    writer.writeheader()
    for i in ids:
        writer.writerow(
            dict(
                unique_key=str(i),
                created_date=JAN,
                status=status,
                agency="DEP",
                portal_updated_at=updated,
            )
        )
    return f.getvalue().encode()


def month(n: int, at: str = AT) -> dict:
    return dict(month=JAN, n=str(n), first=JAN, last=JAN, revised=at)


@pytest.fixture
def bounded(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    monkeypatch.setattr(capture311, "capacity", lambda n: {})
    monkeypatch.setattr(capture311, "PAGE", 2)
    monkeypatch.setattr(edition, "ROOT", tmp_path)
    return tmp_path


def test_interrupt_safe_resume_and_reject_corrupt_raw(
    bounded: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls = []

    def get(client: object, url: str, params: dict) -> bytes:
        calls.append(params)
        if len(calls) == 2:
            raise OSError("interrupted")
        return page(1, 2) if len(calls) == 1 else page(3)

    monkeypatch.setattr(capture311, "get", get)
    with httpx.Client() as client:
        with pytest.raises(OSError):
            capture311.partition(client, bounded, 3, month(3), FEB)
        capture311.partition(client, bounded, 3, month(3), FEB)
        capture311.partition(client, bounded, 3, month(3), FEB)
        assert len(calls) == 3 and calls[1] == calls[2] and "unique_key > '2'" in calls[2]["$where"]
        (bounded / "2025-01-000.csv").write_bytes(page(1, 2, status="Closed"))
        with pytest.raises(ValueError, match="corrupt checkpoint"):
            capture311.partition(client, bounded, 3, month(3), FEB)
        assert len(calls) == 3


def test_identity_and_half_open_bounds() -> None:
    spec = {"start": JAN, "end": FEB}
    for raw in [page(1, 1), page(3, 2), page(1, 2).replace(JAN.encode(), FEB.encode())]:
        with pytest.raises(ValueError):
            capture311.inspect(raw, spec, None, 2)
    assert capture311.inspect(page(2, 3), spec, [JAN, "1"], 2) == [JAN, "3"]


@pytest.mark.parametrize("deleted", [False, True])
def test_incremental_upsert_and_rebase_on_detectable_removal(
    bounded: Path, monkeypatch: pytest.MonkeyPatch, deleted: bool
) -> None:
    first, second = [bounded / key for key in ["1760000000", "1769000000"]]
    first.mkdir()
    second.mkdir()

    def get(client: object, url: str, params: dict) -> bytes:
        if url.endswith("json"):
            assert ":updated_at >=" in params["$where"]
            return b'[{"n":"2"}]'
        if ":updated_at" in params["$where"]:
            return page(2, 4, status="Closed", updated=UPDATED)
        if "unique_key >" not in params["$where"]:
            return page(
                1, 2, updated=UPDATED if deleted and (first / "2025-01.parquet").exists() else AT
            )
        return (
            page(4, updated=UPDATED)
            if deleted and (first / "2025-01.parquet").exists()
            else page(3)
        )

    monkeypatch.setattr(capture311, "get", get)
    with httpx.Client() as client, duckdb.connect() as db:
        capture311.partition(client, first, 3, month(3), FEB)
        pages, proof = build311.raw(first, {"months": [month(3)]})
        build311.stage_month(db, first, month(3), pages, AT)
        prior = {"release": first.name, "manifests": proof}
        n = 3 if deleted else 4
        member = month(n, UPDATED)
        capture311.partition(client, second, n, member, FEB, prior)
        pages, _ = build311.raw(second, {"months": [member]})
        path = build311.stage_month(db, second, member, pages, UPDATED)
        rows = db.execute(
            """SELECT external_request_id,status,category_label,lon FROM
            read_parquet(?) ORDER BY 1""",
            [str(path)],
        ).fetchall()
        assert len(rows) == n and rows[0] == ("1", "Open", "Unspecified (category)", None)
        if deleted:
            assert [r[0] for r in rows] == ["1", "2", "4"]
            assert (second / "superseded-deltas/2025-01/2025-01.json").is_file()
        else:
            assert [r[1] for r in rows] == ["Open", "Closed", "Open", "Closed"]
            assert len(pages) == 1


def test_publish_rollback_and_no_academic_fallback(
    bounded: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    pointer = bounded / "accepted.json"
    monkeypatch.setattr(refresh311, "POINTER", pointer)

    def verified(ref: dict) -> dict:
        if ref["release"] == "rejected":
            raise ValueError("bad image")
        return ref

    monkeypatch.setattr(refresh311, "verify", verified)
    a, b = {"release": "a"}, {"release": "b"}
    refresh311.activate(a)
    with pytest.raises(ValueError, match="No earlier"):
        refresh311.run("rollback")
    refresh311.activate(b)
    sealed = pointer.read_bytes()
    refresh311.activate(b)
    assert sealed == pointer.read_bytes()
    with pytest.raises(ValueError, match="bad image"):
        refresh311.activate({"release": "rejected"})
    assert sealed == pointer.read_bytes()
    refresh311.run("rollback")
    assert json.loads(pointer.read_bytes())["current"] == a
    refresh311.run("rollback")
    assert json.loads(pointer.read_bytes())["current"] == b
    with pytest.raises(ValueError):
        edition.directory("../nyc311")


def test_no_parallel_maintenance_or_implicit_downgrade(
    bounded: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(research_data, "ROOT", bounded / "311")
    lock = bounded / "maintenance/active.lock"
    lock.parent.mkdir()
    with lock.open("a") as handle:
        fcntl.flock(handle, fcntl.LOCK_EX)
        with pytest.raises(SystemExit, match="Another data operation"):
            research_data.maintain("refresh", "311")
    with pytest.raises(SystemExit, match="Select one source"):
        research_data.maintain("rollback", "all")
    pointer = bounded / "accepted.json"
    monkeypatch.setattr(refresh311, "POINTER", pointer)
    monkeypatch.setattr(refresh311, "capture", lambda check: bounded / "1760000000")
    pointer.write_text('{"current":{"release":"1760000001"}}')
    with pytest.raises(ValueError, match="regressed"):
        refresh311.run("refresh")
    assert json.loads(pointer.read_bytes())["current"]["release"] == "1760000001"


def test_reference_pinning_keeps_running_reader_on_prior_edition(
    bounded: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    pointer = bounded / "accepted.json"
    monkeypatch.setenv("CITYQUERY_RESEARCH", "1")
    pointer.write_bytes(b"a")
    assert edition.reference_pointer(pointer) == b"a"
    pointer.write_bytes(b"b")
    assert edition.reference_pointer(pointer) == b"a"
    monkeypatch.setenv("CITYQUERY_RESEARCH", "0")
    assert edition.reference_pointer(pointer) == b"b"


def test_research_pool_rejects_writes_and_external_files(
    bounded: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    file = bounded / "research.duckdb"
    with duckdb.connect(str(file)) as db:
        db.execute("CREATE TABLE research_edition AS SELECT 'frozen' edition,1 population")
    meta = dict(edition="frozen", count=1, bytes=file.stat().st_size, sha256=edition.sha256(file))
    monkeypatch.setattr(edition, "accepted", lambda: (file, meta))
    engine = research.pool()
    try:
        with research.snapshot(engine) as c:
            assert (
                c.exec_driver_sql("SELECT %(v)s", {"v": "' SQL-like data"}).scalar_one()
                == "' SQL-like data"
            )
            for sql in ["DELETE FROM research_edition", "SELECT * FROM read_csv('x.csv')"]:
                with pytest.raises(sa.exc.DBAPIError):
                    c.exec_driver_sql(sql)
        monkeypatch.setattr(research, "TIMEOUT", 0.05)
        with pytest.raises(QueryTimeout), research.snapshot(engine) as c:
            c.exec_driver_sql("select sum(sin(i)) from range(100000000) t(i)").scalar_one()
        with research.snapshot(engine) as c:
            assert c.exec_driver_sql("SELECT 7").scalar_one() == 7
        file.touch()
        with pytest.raises(SchemaUnavailable), research.snapshot(engine):
            pytest.fail("checkout permitted a changed file")
    finally:
        engine.dispose()
    assert edition.sha256(file) == meta["sha256"]
    with pytest.raises(ValueError):
        edition.attest(file, {**meta, "sha256": "0" * 64})
