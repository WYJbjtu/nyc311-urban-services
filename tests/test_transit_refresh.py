"""Small isolated GTFS sources, never the accepted research tree or a network request."""

from datetime import UTC, date, datetime
from pathlib import Path
from types import SimpleNamespace
from zipfile import ZipFile

import duckdb
import pytest

from backend.app.db.edition import sha256
from backend.app.services import transit_store as store
from scripts import refresh_transit as maintenance
from scripts import transit_ingest, transit_verify
from scripts.transit_sources import publish


def fixture(root: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    raw = root / "raw"
    raw.mkdir()
    for module in (transit_ingest, transit_verify):
        monkeypatch.setattr(module, "FEEDS", {"subway": (), "rail": ()})
    for feed in ("subway", "rail"):
        with ZipFile(raw / f"{feed}.zip", "w") as archive:
            for name, body in {
                "agency": "agency_id,agency_timezone\nA,America/New_York",
                "stops": "stop_id,stop_lat,stop_lon,parent_station,location_type\n"
                "01,40.71,-73.98,,1\n02,40.72,-73.99,,1",
                "routes": "route_id,agency_id\n001,A",
                "shapes": "shape_id,shape_pt_sequence,shape_pt_lat,shape_pt_lon\n"
                "s,0,40.71,-73.98\ns,1,40.72,-73.99",
                "trips": "route_id,trip_id,service_id,shape_id\n001,t,S,s",
                "stop_times": "trip_id,arrival_time,departure_time,stop_id,stop_sequence,"
                "pickup_type,drop_off_type\nt,23:59:00,23:59:00,01,1,0,1\n"
                "t,24:03:00,24:03:00,02,2,1,0",
                "calendar_dates": "service_id,date,exception_type\n"
                + ("S,20261225,2" if feed == "subway" else "S,20261225,1"),
                "transfers": "from_stop_id,to_stop_id,from_trip_id,to_trip_id,from_route_id,"
                "to_route_id,transfer_type,min_transfer_time\n01,02,,,,,2,120",
                "feed_info": "feed_publisher_name,feed_version,feed_start_date,feed_end_date\n"
                "X,1,20261223,20261225",
            }.items():
                archive.writestr(f"{name}.txt", f"{body}\n")
            if feed == "subway":
                archive.writestr(
                    "calendar.txt",
                    "service_id,monday,tuesday,wednesday,thursday,"
                    "friday,saturday,sunday,start_date,end_date\nS,1,1,1,1,1,0,0,20261223,20261225\n",
                )
    (raw / "stations.csv").write_text(
        "gtfs_stop_id,gtfs_latitude,gtfs_longitude,complex_id\n"
        "01,40.71,-73.98,C\n02,40.72,-73.99,C\n"
    )
    (raw / "entrances.csv").write_text(
        "gtfs_stop_id,entrance_latitude,entrance_longitude\n01; 02,40.71,-73.98\n"
    )
    (raw / "complexes.csv").write_text("complex_id\nC\n")
    transit_ingest.ingest(root)


def test_namespace_and_overnight(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    fixture(tmp_path, monkeypatch)
    result = transit_verify.audit(tmp_path)
    assert result["daily_trips"] == {
        "subway": {"2026-12-23": 1, "2026-12-24": 1},
        "rail": {"2026-12-25": 1},
    }
    assert result["latest_arrival"] == "24:03:00"
    assert result["overnight_events"] == 2
    with duckdb.connect(str(tmp_path / "gtfs.duckdb")) as db:
        assert db.execute("SELECT DISTINCT route_id FROM trips").fetchall() == [("001",)]
        db.execute("UPDATE stop_times SET arrival_time='00:03:00' WHERE stop_sequence='2'")
        with pytest.raises(ValueError, match="event order"):
            transit_verify.validate(db)
        db.execute("UPDATE trips SET route_id='missing'")
        with pytest.raises(ValueError, match="trips → routes"):
            transit_verify.validate(db)


def test_no_holiday_or_expired_default() -> None:
    days = {"subway": {"2026-12-23": 12, "2026-12-25": 9, "2026-12-29": 12}}
    assert maintenance.representative(days, date(2026, 12, 25)) == "2026-12-29"
    with pytest.raises(ValueError, match="does not cover"):
        maintenance.representative(days, date(2027, 1, 1))


def test_invalid_stage_does_not_replace_accepted(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(store, "ROOT", tmp_path)
    monkeypatch.setenv("CITYQUERY_RESEARCH", "0")
    monkeypatch.setattr(maintenance, "audit", lambda root: {})

    def edition(name: str) -> dict:
        root = store.directory(name)
        root.mkdir()
        for folder in ("walk", "raw", "routing"):
            (root / folder).mkdir()
        for filename in ("route-scan", "gtfs.duckdb", "geo.sqlite", "routing/calls"):
            (root / filename).write_text(name)
        publish(root / "validation.json", {})
        publish(
            root / "manifest.json",
            dict(status=dict(edition=name), artifacts=maintenance.artifacts(root)),
        )
        return {"edition": name, "sha256": sha256(root / "manifest.json")}

    first = edition("20261220T000000Z")
    second = edition("20261221T000000Z")
    maintenance.switch(first)
    maintenance.switch(second)
    assert store.active().name == second["edition"]
    assert store.artifact_digest(store.active(), "route-scan") == sha256(
        store.active() / "route-scan"
    )
    assert maintenance.run("rollback")["edition"] == first["edition"]
    (tmp_path / second["edition"] / "routing/calls").write_text("bad")
    with pytest.raises(ValueError, match="invalid edition files"):
        maintenance.run("rollback")
    assert store.active().name == first["edition"]
    pending = store.directory(datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ"))
    pending.mkdir()
    publish(tmp_path / "pending.json", {"edition": pending.name})
    assert maintenance.stage() == pending
    # The pytest tmpfs isn't the project's storage device. Exercise both gates
    # deterministically without requiring gigabytes of available temporary space.
    disk = SimpleNamespace(free=0)
    monkeypatch.setattr(maintenance.shutil, "disk_usage", lambda path: disk)
    with pytest.raises(ValueError, match="insufficient stage capacity"):
        maintenance.run("refresh")
    assert store.active().name == first["edition"]
    disk.free = 6 * 1024**3
    monkeypatch.setattr(maintenance, "acquire", lambda root: {})
    with pytest.raises(ValueError, match="source unavailable"):
        maintenance.run("refresh")
    assert store.active().name == first["edition"]
    with pytest.raises(ValueError, match="Invalid transit edition"):
        store.directory("../other")
