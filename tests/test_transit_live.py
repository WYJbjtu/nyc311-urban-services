"""Synthetic MTA-shaped protobuf and JSON. Never contact providers or require a city edition."""

import json
import sqlite3
import zipfile
from concurrent.futures import ThreadPoolExecutor
from contextlib import nullcontext
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from google.protobuf.message import Message

from backend.app.api import transit_live as api
from backend.app.db.edition import sha256
from backend.app.services import transit_live as live
from backend.app.services import transit_live_feeds as feeds

NOW = 1798032300


def _message(timestamp: int = NOW) -> Message:
    data = feeds.FeedMessage()
    data.header.gtfs_realtime_version = "2.0"
    data.header.timestamp = timestamp
    return data


def _trip(data: Message, uid: str, stop: str = "117N", route: str = "1") -> Message:
    update = data.entity.add(id=uid).trip_update
    update.trip.trip_id = uid
    update.trip.route_id = route
    update.trip.start_date = "20261223"
    event = update.stop_time_update.add(stop_id=stop)
    event.arrival.time = NOW + 90
    return update


@pytest.fixture
def fixture(monkeypatch: pytest.MonkeyPatch) -> dict:
    clock = SimpleNamespace(seconds=NOW)
    clock.time = clock.monotonic = lambda: clock.seconds
    monkeypatch.setattr(feeds, "time", clock)
    monkeypatch.setattr(live, "time", clock)
    monkeypatch.setattr(feeds, "CACHE", {key: feeds.Slot() for key in feeds.SOURCES})
    monkeypatch.delenv(feeds.BUS_KEY, raising=False)
    catalog = live.Catalog(
        {
            ("subway", "1"): "1",
            ("subway", "GS"): "S",
            ("subway", "FS"): "S",
            ("lirr", "1"): "Babylon Branch",
            ("ferry", "AS"): "AS",
            ("bus", "B1"): "B1",
        },
        {
            ("subway", "117N"): "subway:117",
            ("subway", "117"): "subway:117",
            ("subway", "118"): "subway:118",
            ("lirr", "117"): "lirr:117",
            ("bus", "001"): "mtabs:001",
        },
        {
            "subway:117": {("subway", "1")},
            "subway:118": {("subway", "1")},
            "lirr:117": {("lirr", "1")},
            "mtabs:001": {("bus", "B1")},
        },
    )
    monkeypatch.setattr(live, "_catalog", lambda _: catalog)
    monkeypatch.setattr(live.transit_store, "active", lambda: None)
    data = {
        "1234567": _message(),
        "alerts": _message(),
        "lirr": _message(),
        "bus": _message(),
        "outages": [],
        "equipment": [{"equipmentno": "EL01", "elevatorsgtfsstopid": "119/117", "isactive": "Y"}],
    }

    def fetch(source: feeds.Source) -> bytes:
        key = next(k for k, s in feeds.SOURCES.items() if s == source)
        value = data[key]
        if isinstance(value, Exception):
            raise value
        if isinstance(value, bytes):
            return value
        if isinstance(value, Message):
            return value.SerializeToString()
        return json.dumps(value).encode()

    monkeypatch.setattr(feeds, "_download", fetch)
    return {"data": data, "clock": clock}


def test_live_predictions_updated_cancelled_and_unknown_ids(fixture: dict) -> None:
    data = fixture["data"]["1234567"]
    update = _trip(data, "no-static-trip-match")
    nyct = update.trip.Extensions[feeds.EXT["NyctTrip"]]
    nyct.direction = 1
    nyct.is_assigned = True
    event = update.stop_time_update[0]
    event.Extensions[feeds.EXT["NyctStop"]].actual_track = "4"
    event.departure.time = NOW + 100
    cancelled = _trip(data, "cancelled")
    cancelled.trip.schedule_relationship = cancelled.trip.CANCELED
    _trip(data, "unmatched-stop", "117X")
    _trip(data, "unmatched-route", route="X")
    _trip(data, "unassigned").trip.Extensions[feeds.EXT["NyctTrip"]].is_assigned = False
    _trip(data, "late-update").timestamp = NOW - 70
    _trip(data, "past").stop_time_update[0].arrival.time = NOW - 1
    _trip(data, "skipped").stop_time_update[0].schedule_relationship = event.SKIPPED
    _trip(data, "no-data").stop_time_update[0].schedule_relationship = event.NO_DATA
    _trip(data, "new-enum").stop_time_update[0].MergeFromString(b"\x28\x7f")
    _trip(data, "delay-only").stop_time_update[0].ClearField("arrival")
    result = live.live("subway:117")
    assert result["arrivals"] == [
        {
            "feed": "1234567",
            "route": "1",
            "trip_id": "no-static-trip-match",
            "stop_id": "117N",
            "arrival": feeds.iso(NOW + 90),
            "departure": feeds.iso(NOW + 100),
            "track": "4",
            "direction": "N",
        }
    ]
    assert result["cancellations"] == [
        {"feed": "1234567", "route": "1", "trip_id": "cancelled", "service_date": "20261223"}
    ]
    fixture["clock"].seconds += 12
    event.arrival.time = NOW + 96
    assert live.live("subway:117")["arrivals"][0]["arrival"] == feeds.iso(NOW + 90)
    assert live.live("subway:117", refresh=True)["arrivals"][0]["arrival"] == feeds.iso(NOW + 96)
    cancelled.ClearField("stop_time_update")
    fixture["clock"].seconds += 12
    assert not live.live("subway:117", refresh=True)["cancellations"]
    route = live.live(route="1")
    assert not route["arrivals"] and route["cancellations"][0]["trip_id"] == "cancelled"


def test_rail_and_bus_ids_never_conflate_numeric_lines(
    fixture: dict, monkeypatch: pytest.MonkeyPatch
) -> None:
    update = _trip(fixture["data"]["lirr"], "rail", "117")
    update.stop_time_update[0].Extensions[feeds.EXT["RailStop"]].track = "2"
    assert not live.live("subway:117")["arrivals"]
    rail = live.live("lirr:117", "Babylon Branch")["arrivals"]
    assert rail[0]["track"] == "2" and rail[0]["route"] == "Babylon Branch"
    _trip(fixture["data"]["bus"], "bus", "MTA NYCT_001", "MTA NYCT_B1")
    bus = live.live("mtabs:001")
    assert not bus["arrivals"] and feeds.CACHE["bus"].requests == 0
    assert next(f for f in bus["feeds"] if f["id"] == "bus")["state"] == "key_required"
    monkeypatch.setenv(feeds.BUS_KEY, "only-a-test-value")
    result = live.live("mtabs:001")
    assert result["arrivals"][0]["route"] == "B1" and "only-a-test-value" not in str(result)


def test_alert_times_scopes_and_plain_text(fixture: dict) -> None:
    data = fixture["data"]["alerts"]
    for name, start, end, agency, stop in [
        ("expired", NOW - 100, NOW, "MTASBWY", "117"),
        ("future", NOW + 1, NOW + 3600, "MTASBWY", ""),
        ("planned", NOW, NOW + 90, "MTASBWY", "117"),
        ("line", NOW - 1, NOW + 90, "MTASBWY", ""),
        ("other-stop", NOW - 1, NOW + 90, "MTASBWY", "118"),
        ("other-agency", NOW - 1, NOW + 90, "LI", "117"),
    ]:
        a = data.entity.add(id=name).alert
        a.active_period.add(start=start, end=end)
        a.informed_entity.add(agency_id=agency, route_id="1", stop_id=stop)
        a.header_text.translation.add(language="en", text="<script>untrusted</script>")
        a.Extensions[feeds.EXT["MercuryAlert"]].alert_type = (
            "Planned - Reroute" if name == "planned" else "Delays"
        )
    reports = live.live("subway:117")["alerts"]
    assert [r["id"] for r in reports] == ["planned", "line"]
    assert reports[0]["category"] == "Planned - Reroute" and reports[0]["stations"] == [
        "subway:117"
    ]
    assert reports[1]["title"] == "<script>untrusted</script>" and reports[1]["stations"] == []
    assert [r["id"] for r in live.live(route="1")["alerts"]] == ["planned", "line", "other-stop"]
    fixture["clock"].seconds += 1
    assert live.live("subway:117")["alerts"][0]["id"] == "future"


def test_outages_require_equipment_and_current_flag(fixture: dict) -> None:
    outage = {
        "equipment": "EL01",
        "equipmenttype": "EL",
        "isupcomingoutage": "N",
        "outagedate": "12/23/2026 08:00:00 AM",
        "reason": "Repair",
        "serving": "Street",
    }
    fixture["data"]["outages"] = [
        outage,
        {**outage, "isupcomingoutage": "Y"},
        {**outage, "equipment": "unknown"},
        {**outage, "outagedate": "12/23/2026 09:00:00 AM"},
    ]
    result = live.live("subway:117")
    assert result["outages"] == [
        {
            "equipment": "EL01",
            "type": "EL",
            "location": "Street",
            "reason": "Repair",
            "estimated_return": None,
        }
    ]
    assert next(f for f in result["feeds"] if f["id"] == "outages")["state"] == "untimed"
    assert not live.live("subway:118")["outages"]


@pytest.mark.parametrize("age", [61, -6])
def test_stale_or_clock_skewed_snapshot_never_yields_live_claims(fixture: dict, age: int) -> None:
    data = _message(NOW - age)
    _trip(data, "train")
    fixture["data"]["1234567"] = data
    result = live.live("subway:117")
    assert result["feeds"][0]["state"] == "stale" and not result["arrivals"]
    assert result["feeds"][0]["feed_time"] == feeds.iso(NOW - age)


def test_cache_is_single_flight_and_freshness_rechecked(fixture: dict) -> None:
    snapshot = fixture["data"]["1234567"]
    snapshot.header.timestamp = NOW - 59
    _trip(snapshot, "train")
    with ThreadPoolExecutor(6) as pool:
        results = list(pool.map(lambda _: live.live("subway:117", refresh=True), range(6)))
    assert all(result["arrivals"] for result in results)
    assert feeds.CACHE["1234567"].requests == 1 and feeds.CACHE["1234567"].hits == 5
    fixture["clock"].seconds += 2
    assert not live.live("subway:117")["arrivals"]
    assert feeds.CACHE["1234567"].requests == 1


def test_fail_closed_and_respect_retry_after(fixture: dict) -> None:
    _trip(fixture["data"]["1234567"], "fresh")
    assert live.live("subway:117")["arrivals"]
    fixture["clock"].seconds += 11
    fixture["data"].update(
        {"1234567": feeds.RateLimit(120), "alerts": TimeoutError(), "outages": [{"new": "shape"}]}
    )
    failed = live.live("subway:117", refresh=True)
    assert not failed["arrivals"] and not failed["alerts"] and not failed["outages"]
    states = {f["id"]: f["state"] for f in failed["feeds"]}
    assert states == {
        "1234567": "rate_limited",
        "alerts": "unavailable",
        "equipment": "untimed",
        "outages": "invalid",
    }
    fixture["clock"].seconds += 90
    fixture["data"]["1234567"] = b"not a feed"
    assert live.live("subway:117", refresh=True)["feeds"][0]["state"] == "rate_limited"
    fixture["clock"].seconds += 31
    assert live.live("subway:117")["feeds"][0]["state"] == "invalid"
    assert feeds._retry_delay("125") == 125 and feeds._retry_delay("bad") == 60


@pytest.mark.parametrize(
    "change", ["version", "timestamp", "differential", "unknown-delta", "wrong-entity"]
)
def test_rejects_changed_schema_and_deltas(fixture: dict, change: str) -> None:
    data = fixture["data"]["1234567"]
    if change == "version":
        data.header.gtfs_realtime_version = "3.0"
    elif change == "timestamp":
        data.header.ClearField("timestamp")
    elif change == "differential":
        data.header.incrementality = 1
    elif change == "unknown-delta":
        data.header.MergeFromString(b"\x10\x7f")
    else:
        data.entity.add(id="alert").alert.informed_entity.add(route_id="1")
    assert live.live(route="1")["feeds"][0]["state"] == "invalid"


def test_live_routes_query_contract_and_passive_status(fixture: dict) -> None:
    app = FastAPI()
    app.include_router(api.router)
    with TestClient(app) as client:
        status = client.get("/live/status")
        assert status.status_code == 200 and status.headers["cache-control"] == "no-store"
        assert all(f["requests"] == 0 for f in status.json()["feeds"])
        for query in [
            "",
            "?route=S",
            "?station=subway:missing",
            "?route=1&station=lirr:117",
            "?url=anything",
        ]:
            assert client.get("/live" + query).status_code == 422
        assert client.get("/live?route=AS").json()["feeds"] == []
        assert all(slot.requests == 0 for slot in feeds.CACHE.values())
        report = client.get("/live?station=subway:117&route=1&refresh=true")
        assert report.status_code == 200 and report.headers["cache-control"] == "no-store"
        assert len(report.json()["feeds"]) == 4


@pytest.mark.parametrize("status", [302, 429])
def test_keyed_provider_no_redirect_and_429_cooldown(
    monkeypatch: pytest.MonkeyPatch, status: int
) -> None:
    monkeypatch.setenv(feeds.BUS_KEY, "synthetic+key")
    paths = []
    response = SimpleNamespace(status=status, getheader=lambda _: "180")

    def connection(host: str, timeout: int) -> SimpleNamespace:
        assert host == "gtfsrt.prod.obanyc.com" and timeout > 0
        return SimpleNamespace(
            request=lambda verb, path, headers: paths.append(path),
            getresponse=lambda: nullcontext(response),
            close=lambda: None,
        )

    monkeypatch.setattr(feeds, "HTTPSConnection", connection)
    slot = feeds.Slot()
    start = feeds.time.monotonic()
    report, _ = slot.get(feeds.SOURCES["bus"], True)
    assert paths == ["/tripUpdates?key=synthetic%2Bkey"]
    assert "synthetic" not in str(report)
    if status == 429:
        assert report.state == "rate_limited" and slot.retry >= start + 180
    else:
        assert report.state == "unavailable"


def test_real_alias_logic_requires_confirmed_platform_and_unambiguous_bus(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    with sqlite3.connect(tmp_path / "geo.sqlite") as db:
        db.executescript("""
          CREATE TABLE routes(feed, route_id, label, mode);
          CREATE TABLE calls(feed,route_id,raw);
          CREATE TABLE aliases(raw,id);
          INSERT INTO routes VALUES ('subway','1','1','subway'),
             ('mtabs','M1','M1','bus'),('queens','Q1','Q1','bus');
          INSERT INTO calls VALUES ('subway','1','subway:117'),
             ('mtabs','M1','mtabs:10'),('queens','Q1','queens:10');
          INSERT INTO aliases SELECT raw,raw FROM calls;
        """)
    (tmp_path / "raw").mkdir()
    source = tmp_path / "raw/subway.zip"
    with zipfile.ZipFile(source, "w") as archive:
        archive.writestr("stops.txt", "stop_id,parent_station\n117,\nP1,117\n")
    monkeypatch.setattr(live.transit_store, "artifact_digest", lambda *_: sha256(source))
    catalog = live._catalog(tmp_path)
    assert catalog.station("subway", "P1") == "subway:117"
    assert catalog.station("subway", "117N") is None
    assert catalog.station("bus", "10") is None
