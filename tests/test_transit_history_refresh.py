"""Historical transit receipts use an isolated fixture tree; no external calls or accepted data."""

import csv
import gzip
from datetime import date
from pathlib import Path

import duckdb
import httpx
import pytest

from scripts import refresh_transit_history as editions
from scripts import transit_history_sources as source
from scripts import transit_history_verify as audit


def daily(days: int = 1) -> dict:
    return {
        "id": source.DAILY,
        "name": "MTA Daily Ridership and Traffic",
        "rowsUpdatedAt": days,
        "viewLastModified": days,
        "tableId": 12,
        "viewType": "tabular",
        "publicationStage": "published",
        "metadata": {
            "custom_fields": {
                "Dataset Information": {"Agency": "Metropolitan Transportation Authority"}
            }
        },
        "columns": [
            {
                "fieldName": "date",
                "dataTypeName": "calendar_date",
                "cachedContents": {
                    "smallest": "2025-01-01",
                    "largest": f"2025-01-{days:02}",
                    "count": str(days),
                    "null": "0",
                },
            },
            {"fieldName": "mode", "dataTypeName": "text"},
            {"fieldName": "count", "dataTypeName": "number"},
        ],
    }


def receipt(folder: Path, stem: str, rows: list[list]) -> None:
    path = folder / f"{stem}.csv.gz"
    with gzip.open(path, "wt", newline="") as f:
        csv.writer(f).writerows(rows)
    source.store(
        folder / f"{stem}.json",
        dict(
            sha256=source.digest(path),
            received=100,
            seconds=1,
            acquired="2025-02-01",
            bytes=path.stat().st_size,
        ),
    )


def daily_fixture(monkeypatch: pytest.MonkeyPatch, days: int = 1) -> Path:
    info = {source.DAILY: daily(days)}
    monkeypatch.setattr(editions, "metadata", lambda _sources: info)
    folder = editions.stage(info)
    dates = [f"2025-01-{n:02}" for n in range(1, days + 1)]
    receipt(
        folder,
        source.DAILY + "-rows",
        [["date", "mode", "count"], *[[d, "Subway", 10] for d in dates]],
    )
    receipt(folder, source.DAILY + "-check", [["date", "raw_rows"], *[[d, 1] for d in dates]])
    return folder


def test_no_writes_on_import_and_guarded_staging(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setattr(editions, "ROOT", tmp_path)
    assert not editions.status()["available"]
    assert not list(tmp_path.iterdir())
    with pytest.raises(FileNotFoundError):
        editions.active()
    with pytest.raises(ValueError, match="bad history edition"):
        editions.directory("../other")
    (tmp_path / "capture").symlink_to(tmp_path)
    with pytest.raises(ValueError, match="linked"):
        editions.stage({})


def test_source_identity_schema_and_grain() -> None:
    info = daily()
    source.validate(source.DAILY, info)
    info["columns"][1]["fieldName"] = "agency"
    with pytest.raises(ValueError, match="schema"):
        source.validate(source.DAILY, info)
    with pytest.raises(ValueError, match="identity"):
        source.validate(source.BUS, info)
    feb = source.hourly_query(source.SUBWAY, date(2025, 2, 1))
    assert feb["$order"] == feb["$group"] == "transit_timestamp,transit_mode,station_complex_id"
    assert "< '2025-03-01'" in feb["$where"]
    assert "sum(transfers)" in feb["$select"] and "sum(ridership)" in feb["$select"]
    assert source.hourly_query(source.BUS, source.FIRST)["$group"] == "transit_timestamp,bus_route"


def test_rollback_verifies_target_before_switch(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setattr(editions, "ROOT", tmp_path)
    parts = {source.DAILY: ["rows"]}
    folder = daily_fixture(monkeypatch)
    first = editions.publish(folder, parts)
    original = editions.active()
    assert editions.status() == first == editions.run("verify")
    second = editions.publish(daily_fixture(monkeypatch, 2), parts)
    assert second != first and second["sources"][0]["rows"] == 2
    assert editions.run("rollback") == first
    assert editions.run("rollback") == second
    original.write_bytes(b"corrupt predecessor")
    with pytest.raises(ValueError, match="artifact"):
        editions.run("rollback")
    assert editions.run("verify") == second


def test_interruption_and_changed_source(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setattr(editions, "ROOT", tmp_path)
    folder = daily_fixture(monkeypatch)
    parts = {source.DAILY: ["rows"]}
    first = editions.publish(folder, parts)
    monkeypatch.setattr(editions, "metadata", lambda _: {source.DAILY: daily(2)})
    with pytest.raises(ValueError, match="source revised"):
        editions.publish(folder, parts)
    assert editions.status() == first
    folder = daily_fixture(monkeypatch, 2)
    receipt(folder, source.DAILY + "-check", [["date", "raw_rows"], ["2025-01-01", 2]])
    with pytest.raises(ValueError, match="truncated"):
        editions.publish(folder, parts)
    assert editions.status() == first
    with pytest.raises(ValueError, match="Invalid staged receipt"):
        source.fetch(folder, source.DAILY + "-rows", source.DAILY, {"$limit": "1"})


def test_duplicate_native_metric_rejected(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setattr(editions, "ROOT", tmp_path)
    folder = daily_fixture(monkeypatch)
    receipt(
        folder,
        source.DAILY + "-rows",
        [["date", "mode", "count"], ["2025-01-01", "Bus", 22], ["2025-01-01", "Bus", 12]],
    )
    receipt(folder, source.DAILY + "-check", [["date", "raw_rows"], ["2025-01-01", 2]])
    with pytest.raises(ValueError, match="duplicate"):
        editions.publish(folder, {source.DAILY: ["rows"]})
    assert not editions.status()["available"]


def test_independent_raw_fare_check_and_missing_months(tmp_path: Path) -> None:
    receipt(
        tmp_path,
        source.BUS + "-sample",
        [["bus_route", "ridership", "transfers"], ["Q10", 45, 8], ["Q10", 23, 2]],
    )
    with duckdb.connect() as db:
        db.execute("""CREATE TABLE "gxb3-akrn" AS SELECT
            TIMESTAMP '2025-02-01 08:00:00' transit_timestamp,'Q10' bus_route,
            68 ridership,10 transfers,2 raw_rows""")
        args = (db, tmp_path, source.BUS, ["2025-02"], date(2025, 2, 1), 9)
        report = audit.verify_hourly(*args)
        assert report["missing_months"] == ["2025-01"]
        assert report["spot_check"]["ridership"] == 68
        assert report["spot_check"]["transfers"] == 10
        db.execute('UPDATE "gxb3-akrn" SET ridership=78')
        with pytest.raises(ValueError, match="fare aggregation"):
            audit.verify_hourly(*args)


@pytest.mark.parametrize("compressed", [True, False])
def test_stream_retry_and_resume(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, compressed: bool
) -> None:
    payload = b"date,mode,count\n2025-01-01,Subway,100\n"
    requests = []
    pauses = []

    def respond(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        if len(requests) == 1:
            return httpx.Response(429, headers={"retry-after": "80"})
        headers = {"content-type": "text/csv; charset=utf-8"}
        if compressed:
            headers["content-encoding"] = "gzip"
        stream = httpx.ByteStream(gzip.compress(payload) if compressed else payload)
        return httpx.Response(200, headers=headers, stream=stream)

    with httpx.Client(transport=httpx.MockTransport(respond)) as mock:
        monkeypatch.setattr(source.httpx, "stream", mock.stream)
        monkeypatch.setattr(source.time, "sleep", pauses.append)
        args = (tmp_path, "one", source.DAILY, {"$select": "date,mode,count"})
        (tmp_path / "one.csv.part").write_bytes(b"incomplete")
        completed = source.fetch(*args)
        assert source.fetch(*args) == completed
        assert pauses == [80] and len(requests) == 2
        assert gzip.decompress((tmp_path / "one.csv.gz").read_bytes()) == payload
        (tmp_path / "one.csv.gz").write_bytes(b"corrupt")
        with pytest.raises(ValueError, match="Invalid staged receipt"):
            source.fetch(*args)
        assert len(requests) == 2


def test_minimum_storage(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    from types import SimpleNamespace

    monkeypatch.setattr(source.shutil, "disk_usage", lambda _: SimpleNamespace(free=10))
    with pytest.raises(OSError, match="free"):
        source.capacity(tmp_path)
