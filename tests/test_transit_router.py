"""Private-data-free timetable regression cases; includes the actual offline compiler."""

import json
import shutil
from datetime import date, datetime
from pathlib import Path
from unittest.mock import Mock

import duckdb
import numpy as np
import pytest
from pydantic import ValidationError

from backend.app.schemas.transit import JourneyRequest, Travel
from backend.app.services import transit_dates, transit_router
from backend.app.services.transit_dates import NY, Calendar, departure, zero
from backend.app.services.transit_router import Network
from scripts import transit_build


def test_new_york_service_epoch_and_ambiguous_time() -> None:
    march, november = date(2026, 3, 8), date(2026, 11, 1)
    for day, clock in [(march, "02:10"), (november, "01:20")]:
        with pytest.raises(ValueError, match="repeated"):
            departure(day, clock)
        assert departure(day, "08:00") - zero(day) == 28800
    assert datetime.fromtimestamp(zero(march), NY).hour == 23
    assert datetime.fromtimestamp(zero(november), NY).hour == 1
    assert zero(date(2026, 12, 23)) + transit_build.seconds("25:15:00") == departure(
        date(2026, 12, 24), "01:15"
    )


def test_edition_not_union_and_exception_replaces_weekly() -> None:
    cal = Calendar(
        [((f, "w"), "20260101", "20261231", (True,) * 7) for f in ("subway", "supplement", "bus")],
        {"20261225": {("bus", "w"): False, ("bus", "holiday"): True, ("rail", "only"): True}},
        date(2026, 12, 23),
    )
    assert cal.select(date(2026, 12, 25), False) == {
        ("supplement", "w"),
        ("bus", "holiday"),
        ("rail", "only"),
    }
    assert ("subway", "w") in cal.select(date(2026, 12, 25), True)
    assert ("supplement", "w") in cal.select(date(2026, 12, 29), False)
    assert ("supplement", "w") not in cal.select(date(2026, 12, 30), False)


def test_headways_and_inputs_fail_closed() -> None:
    assert list(transit_build.instances("25:00:00", "25:20:00", "600", "1")) == [90000, 90600]
    with pytest.raises(ValueError):
        transit_build.instances("10:00:00", "12:00:00", "600", "0")
    assert transit_build.mode("ferry", "RES", "3") == "bus"
    assert transit_build.mode("supplement", "SI", "1") == "sir"
    for patch in ({"lat": 1}, {"walk_m": -1}, {"modes": ["auto"]}, {"time": "24:15"}):
        with pytest.raises(ValidationError):
            JourneyRequest.model_validate(dict(origin="a", destination="b", **patch))


def test_forbidden_edge_replaces_street_transfer(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    folder = tmp_path / "routing"
    folder.mkdir()
    (folder / "meta.json").write_text(
        json.dumps({"shuttle": [], "stops": {"bus:a": [], "bus:b": []}})
    )
    monkeypatch.setattr(
        transit_build, "Walk", lambda _: Mock(transfers=lambda: [("bus:a", "bus:b", 1)])
    )
    with duckdb.connect() as db:
        db.execute("""CREATE TABLE transfers AS SELECT 'bus' feed, 'a' from_stop_id,'b' to_stop_id,
            '3' transfer_type, NULL min_transfer_time, NULL from_trip_id, NULL to_trip_id,
            NULL from_route_id, NULL to_route_id""")
        transit_build.connections(tmp_path, db, Mock())
    assert np.fromfile(folder / "links", dtype="<i4").reshape(-1, 4)[:, :2].tolist() == [
        [0, 0],
        [1, 1],
    ]


@pytest.mark.skipif(shutil.which("g++") is None, reason="native timetable compiler not installed")
def test_scan_real_binary(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    # Trips 4 and 5 look fastest but prohibit pickup and drop-off respectively.
    # The 10s change to trip 1 misses a minute-long minimum unless explicitly timed.
    folder = tmp_path / "routing"
    folder.mkdir()
    transit_build.compile_engine(tmp_path)
    entries = [
        (0, 1, 60, 120, 3, 3),
        (1, 2, 130, 240, 3, 3),
        (1, 2, 180, 300, 3, 3),
        (0, 2, 600, 900, 3, 3),
        (0, 2, 10, 30, 2, 3),
        (0, 2, 10, 40, 3, 1),
    ]
    calls, trips = [], []
    for i, (a, b, dep, arr, pick, drop) in enumerate(entries):
        trips.append((0, 1, 2 * i, 2 * i + 2, i, 0))
        calls.extend([(a, dep, dep, pick, 1), (b, arr, arr, drop, 2)])
    np.asarray(calls, dtype="<i4").tofile(folder / "calls")
    np.asarray(trips, dtype="<i4").tofile(folder / "trips")
    np.asarray([(1, 1, 0, 60)], dtype="<i4").tofile(folder / "links")
    (folder / "timed").touch()
    (folder / "internal.json").write_text("[]")
    (folder / "meta.json").write_text(
        json.dumps(
            {
                "stops": {f"bus:{i}": [str(i), float(i), 0.0] for i in range(3)},
                "services": [["bus", "all"]],
                "modes": ["bus", "ferry"],
            }
        )
    )
    monkeypatch.setattr(transit_router, "Walk", Mock())
    monkeypatch.setattr(transit_dates, "service_offsets", lambda *_: {("bus", "all"): [0]})
    net = Network(tmp_path)
    origin = {"id": "bus:0", "mode": "bus", "lon": 0, "lat": 0}
    dest = {"id": "bus:2", "mode": "bus", "lon": 2, "lat": 0}

    def scan(**kwargs: object) -> list:
        q = Travel.model_validate({"destination": "bus:2", "walk_m": 0, **kwargs})
        return net.scan(q, date(2026, 12, 23), 0, [origin], dest, 1, False)[0, 0]

    assert scan()[0].seconds == 300 and scan()[0].transfers == 1
    assert scan(max_transfers=0)[0].seconds == 900
    assert scan(preference="fewer_transfers")[0].seconds == 900
    assert not scan(modes=["ferry"])
    np.asarray([(1, 0, 1)], dtype="<i4").tofile(folder / "timed")
    assert scan()[0].seconds == 240
