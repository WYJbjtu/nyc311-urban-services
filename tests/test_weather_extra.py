"""Coverage, NOAA byte ranges, local days and no implicit station/grid exchange."""

import hashlib
import json
import sqlite3
from contextlib import closing
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

import pytest

from backend.app.ai import weather
from backend.app.ai.datasets import VARIABLES, Member, Station, Study, StudyResult
from backend.app.ai.semantic import InvalidAction, Unverified
from backend.app.ai.weather_stats import describe
from backend.app.ai.weather_store import SCHEMA, UNITS
from scripts.weather_extra import EXTRA_SCHEMA, grid_row, sources, summarize

SITE = "USW00094728"
EXTRA = "NOSC8518750"


def test_ncei_county_not_state_fips_and_noncalendar_sentinel() -> None:
    cells = ["cty", "30005", "NY: Bronx County", "2025", "02", "PRCP"] + ["0.00"] * 28
    row = ",".join(cells + ["-999.99"] * 3)
    assert grid_row(row, "005", 2, "PRCP")[-1] == ("2025-02-28", 0.0)
    for original, wrong in [
        ("30005", "36005"),
        ("Bronx", "Queens"),
        ("0.00", "-999.99"),
        ("-999.99", "0.00"),
    ]:
        with pytest.raises(ValueError):
            grid_row(row.replace(original, wrong, 1), "005", 2, "PRCP")
    spans = [span for url, span in sources().values() if "-cty-" in url]
    assert len(spans) == 100 and len(set(spans)) == 5 and all(spans)


def test_ny_local_days_use_hour_slots_and_dst() -> None:
    march_ninth = datetime(2025, 3, 9, 5, tzinfo=UTC)
    observations = {march_ninth + timedelta(hours=i): 0.0 for i in range(23)}
    observations[march_ninth - timedelta(hours=1)] = 11
    observations[march_ninth + timedelta(hours=23)] = 12
    days = summarize(observations)
    assert days[67] == ("2025-03-09", 23, 23, 23, 0.0)
    assert days[68] == ("2025-03-10", 24, 1, 1, None)
    for i in range(3):
        observations[march_ninth + timedelta(hours=i)] = None
    assert summarize(observations)[67] == ("2025-03-09", 23, 23, 20, None)


def test_weekly_preserves_all_daily_statistics_and_zero_rain() -> None:
    q = Study(operation="summary", variable="PRCP", grain="week")
    obs = {(SITE, d): (0.0, False) for d in q.days}
    obs[SITE, q.days[0]] = 10.0, False
    obs[SITE, q.days[-1]] = 20.0, False
    for gap in [False, True]:
        if gap:
            del obs[SITE, q.days[10]]
        s = weather.build(q, SITE, "station", [Member(id=SITE)], obs, None)
        result = StudyResult(query=q, id="W1", stations=[], series=[s])
        describe(result, [0])
        m = result.rows[0].metrics
        assert m["daily_n"] == 304 - gap and m["n"] == 42 - gap
        assert m["partial_weeks"] == 2 and m["edge_days"] == 10
        assert m["missing_days"] == m["gaps"] == int(gap)
        assert m["sum_mm"] == 0.0 and m["daily_sum_mm"] == 30.0


def test_complete_proxy_does_not_conceal_explicit_local_selection() -> None:
    q = Study(operation="summary", variable="PRCP", boroughs=["BRONX"])
    sites = [
        Station(
            id=s,
            name=s,
            lat=40.85,
            lon=x,
            borough=area,
            distance_km=0,
            days={**dict.fromkeys(VARIABLES, 0), "PRCP": n},
        )
        for s, x, area, n in [(SITE, -73.85, "BRONX", 300), (EXTRA, -73.87, "QUEENS", 304)]
    ]
    anchor = (-73.85, 40.85)
    kind, group = weather.select(q, sites, "BRONX", anchor, False)
    assert kind == "proxy" and group[0].id == EXTRA
    kind, group = weather.select(
        q.model_copy(update={"stations": [SITE]}), sites, "BRONX", anchor, False
    )
    assert kind == "station" and group[0].id == SITE


def make_snapshot(path: Path, base_digest: str | None = None) -> str:
    path.parent.mkdir()
    with closing(sqlite3.connect(path)) as db, db:
        db.executescript(SCHEMA + EXTRA_SCHEMA)
        sid = EXTRA if base_digest else SITE
        db.execute(
            "INSERT INTO stations VALUES(?,?,?,?,?,?,?,?)",
            (sid, sid, 40.7, -74, None, 1, None, "NOAA NOS CO-OPS"),
        )
        db.execute(
            "INSERT INTO observations VALUES(?,?,?,?,?,?,?,?)",
            (sid, "2025-01-01", "TAVG", 1, "observed", "", sid, "degC"),
        )
        if base_digest:
            db.execute(
                "INSERT INTO area_daily VALUES(?,?,?,?,?,?,?)",
                ("BRONX", "36005", "2025-01-01", "PRCP", 0, "mm", "file"),
            )
    sha = hashlib.sha256(path.read_bytes()).hexdigest()
    path.with_suffix(".json").write_text(
        json.dumps(dict(sqlite_sha256=sha, units=UNITS, baseline_sha256=base_digest))
    )
    return sha


def test_grid_and_instruments_never_pooled(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    path = tmp_path / "weather/accepted.sqlite"
    extra = tmp_path / "weather-extra/accepted.sqlite"
    make_snapshot(extra, make_snapshot(path))
    monkeypatch.setattr(weather, "STORE", path)
    q = Study(operation="summary", end_inclusive="2025-01-01", boroughs=["BRONX"], variable="PRCP")
    auto = weather.analyze(q, "W1", None)
    assert auto.series[0].method == "grid" and not auto.series[0].members
    assert auto.distance_origin is None and not auto.stations
    assert auto.rows[0].metrics["daily_sum_mm"] == 0
    grid = Study(
        operation="association",
        end_inclusive=q.start,
        method="grid",
        variable="PRCP",
        boroughs=["BRONX"],
    )
    r = weather.analyze(grid, "W2", {("", date(2025, 1, 1)): 7})
    assert r.series[0].points[0].count == 7
    assert not weather.analyze(q.model_copy(update={"stations": [EXTRA]}), "W3", None).series
    with pytest.raises(InvalidAction):
        weather.analyze(grid, "W4", {}, (-74, 40.7))
    t = q.model_copy(update={"variable": "TAVG", "stations": [EXTRA]})
    proxy = weather.analyze(t, "W5", None, (-74, 40.7))
    assert proxy.distance_origin == "landmark" and proxy.rows[0].metrics["km"] == 0
    assert "NOAA NOS CO-OPS" in json.dumps(proxy.public())
    assert "lat" not in proxy.public() and "points" not in proxy.public()["series"][0]
    with extra.open("ab") as stream:
        stream.write(b"corrupted")
    with pytest.raises(Unverified):
        weather.analyze(q, "W6", None)
