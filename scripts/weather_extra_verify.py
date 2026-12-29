"""Read-only independent raw, hourly, weekly and station-selection checks; no 311 or LLM."""

import csv
import hashlib
import json
import math
import sqlite3
from collections import defaultdict
from contextlib import closing
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from zoneinfo import ZoneInfo

from pyproj import Geod

from backend.app.ai import weather
from backend.app.ai.datasets import Study
from backend.app.ai.places import find_places
from backend.app.ai.weather_store import BASE, EDITION_KEY, END, START
from scripts.weather import save

ROOT = BASE / "weather-extra"
RAW = ROOT / "raw"
NY = ZoneInfo("America/New_York")
DAYS = [(START + timedelta(days=i)).isoformat() for i in range((END - START).days + 1)]
COUNTIES = {
    "36005": "BRONX",
    "36047": "BROOKLYN",
    "36061": "MANHATTAN",
    "36081": "QUEENS",
    "36085": "STATEN ISLAND",
}


def check_grid(db: sqlite3.Connection) -> dict:
    expected = {}
    for file in RAW.glob("*-cty-*.csv"):
        values = file.read_text().strip().split(",")
        kind, code, title, year, month, var = values[:6]
        fips = "36" + code[2:]
        assert kind == "cty" and code.startswith("30") and title.startswith("NY: ")
        assert START.year <= int(year) <= END.year and var in {"PRCP", "TAVG"} and fips in COUNTIES
        product = file.name.split("-")[-1]
        assert product in {"scaled.csv", "prelim.csv"}
        assert file.name == f"{fips[2:]}-{var.lower()}-{year}{month}-cty-{product}"
        assert len(values) == 37
        for i, cell in enumerate(values[6:], 1):
            day = f"{year}-{month}-{i:02}"
            if day not in DAYS:
                assert Decimal(cell) == Decimal("-999.99")
                continue
            if product == "prelim.csv" and Decimal(cell) == Decimal("-999.99"):
                continue
            key = COUNTIES[fips], day, var
            assert key not in expected
            expected[key] = Decimal(cell)
    assert len(expected) >= (END.replace(day=1) - START).days * 10
    seen = set()
    for area, fips, day, var, value, unit in db.execute(
        "SELECT borough,fips,date,variable,value,unit FROM area_daily"
    ):
        key = area, day, var
        assert key not in seen and COUNTIES[fips] == area
        assert expected[key] == Decimal(str(value)) and unit == ("mm" if var == "PRCP" else "degC")
        seen.add(key)
    assert seen == set(expected)
    return expected


def check_hours(db: sqlite3.Connection) -> dict:
    # Reconstruct UTC slots directly, using the actual March transition as a second clock.
    result = {}
    for sid, network in db.execute("SELECT id,network FROM stations ORDER BY id"):
        samples = {}
        if network == "NOAA NOS CO-OPS":
            for file in RAW.glob(sid[-7:] + ("-??????.json" if EDITION_KEY else "-??.json")):
                for obs in json.loads(file.read_text())["data"]:
                    ts = obs["t"][:13]
                    assert ts not in samples and obs["t"].endswith(":00")
                    samples[ts] = (
                        Decimal(obs["v"])
                        if obs["v"] and not any(map(int, obs["f"].split(",")))
                        else None
                    )
        else:
            assert sid == "USI0000KJRB" and network == "IEM NY_ASOS"
            with (RAW / "JRB.csv").open() as stream:
                for _, stamp, t, _ in list(csv.reader(stream))[1:]:
                    assert stamp[:13] not in samples
                    samples[stamp[:13]] = None if t == "M" else (Decimal(t) - 32) * 5 / 9
        approved = dict(
            db.execute(
                "SELECT date,value FROM observations WHERE station=? "
                "AND variable='TAVG' AND unit='degC'",
                (sid,),
            )
        )
        quality = db.execute(
            "SELECT date,expected,reported,valid,used FROM hourly_quality "
            "WHERE station=? ORDER BY date",
            (sid,),
        ).fetchall()
        assert [row[0] for row in quality] == DAYS
        midnight = datetime(2025, 1, 1, 5, tzinfo=UTC)
        for day, needed, reported, valid, used in quality:
            dt = date.fromisoformat(day)
            spring = dt.month == 3 and dt.weekday() == 6 and 8 <= dt.day <= 14
            fall = dt.month == 11 and dt.weekday() == 6 and dt.day <= 7
            assert needed == (23 if spring else 25 if fall else 24)
            hours = [midnight + timedelta(hours=i) for i in range(needed)]
            assert all(t.astimezone(NY).date().isoformat() == day for t in hours)
            midnight += timedelta(hours=needed)
            slots = [
                samples.pop(t.strftime("%Y-%m-%d %H"))
                for t in hours
                if t.strftime("%Y-%m-%d %H") in samples
            ]
            readings = [v for v in slots if v is not None and -50 <= v <= 55]
            assert (len(slots), len(readings)) == (reported, valid)
            # Only 2 missing slots are allowed; no six-hour block can be empty.
            assert bool(used) == (needed - valid <= 2) == (day in approved)
            if used:
                assert abs(Decimal(str(approved[day])) - sum(readings) / valid) <= Decimal(
                    "0.00000051"
                )
        assert not samples
        result[sid] = {"hours": sum(row[3] for row in quality), "days": len(approved)}
    assert (
        sum(v["days"] for v in result.values())
        == db.execute("SELECT count(*) FROM observations").fetchone()[0]
    )
    return result


def check_summaries(grid: dict) -> list[dict]:
    samples = defaultdict(dict)
    sites = {}
    for root in (ROOT.parent / "weather", ROOT):
        with closing(
            sqlite3.connect((root / "accepted.sqlite").as_uri() + "?mode=ro", uri=True)
        ) as db:
            for sid, lon, lat, area in db.execute("SELECT id,lon,lat,borough FROM stations"):
                assert sid not in sites
                sites[sid] = (lon, lat, area)
            for sid, var, day, val in db.execute(
                "SELECT station,variable,date,value FROM observations "
                "WHERE variable IN ('TAVG','PRCP')"
            ):
                assert day not in samples[sid, var]
                samples[sid, var][day] = Decimal(str(val))
    assert len(sites) == 142
    earth = Geod(ellps="WGS84")
    landmarks = find_places("Citi Field and Yankee Stadium")
    assert len(landmarks) == 2
    reports = []
    for place in [None, *landmarks]:
        for method in ["auto"] if place else ["auto", "grid"]:
            for var in ("TAVG", "PRCP"):
                options = dict(
                    operation="summary",
                    variable=var,
                    method=method,
                    by_borough=not place,
                    boroughs=[place.borough] if place else [],
                )
                anchor = (place.lon, place.lat) if place else None
                daily, weekly = [
                    weather.analyze(Study(grain=g, **options), "W1", None, anchor)
                    for g in ("day", "week")
                ]
                assert len(daily.series) == (1 if place else 5)
                for i, s in enumerate(daily.series):
                    area = s.label.split(" · ")[0]
                    selected = {m.id for m in s.members}
                    if method == "grid":
                        assert not selected and s.method == "grid"
                        xs = [grid[area, d, var] for d in DAYS]
                    else:
                        origin = anchor or weather.centers()[area]
                        full = {
                            sid: earth.inv(lon, lat, *origin)[2] / 1000
                            for sid, (lon, lat, _) in sites.items()
                            if len(samples[sid, var]) == 304
                        }
                        local = {sid for sid in full if sites[sid][2] == area}
                        if place or not local:
                            local = {min(full, key=full.get)}
                            assert s.method == "proxy" and full[next(iter(local))] <= 30
                        assert selected == local
                        assert all(abs(m.distance_km - full[m.id]) <= 0.00051 for m in s.members)
                        xs = [
                            sum(samples[sid, var][d] for sid in selected) / len(selected)
                            for d in DAYS
                        ]
                    assert all(
                        math.isclose(float(x), point.value, abs_tol=1e-9)
                        for x, point in zip(xs, s.points, strict=True)
                    )
                    summary = daily.rows[i].metrics
                    chart = weekly.rows[i].metrics
                    assert (
                        chart["n"] == 42
                        and chart["partial_weeks"] == 2
                        and chart["edge_days"] == 10
                    )
                    assert [p.value is None for p in weekly.series[i].points] == [True] + [
                        False
                    ] * 42 + [True]
                    for stats in (summary, chart):
                        assert stats["daily_n"] == 304 and stats["missing_days"] == 0
                        assert abs(float(sum(xs) / 304) - stats["daily_mean"]) < 0.000051
                        if var == "PRCP":
                            assert abs(float(sum(xs)) - stats["daily_sum_mm"]) < 0.000051
                    reports.append(
                        dict(
                            scope=place.name if place else area,
                            source=s.method,
                            variable=var,
                            stations_km={m.id: m.distance_km for m in s.members},
                            days=304,
                            mean=summary["daily_mean"],
                            sum_mm=summary.get("daily_sum_mm"),
                        )
                    )
    return reports


def check_original() -> dict:
    """Read only the original 138 sites. Compare all 304 daily city panel values."""
    path = ROOT.parent / "weather" / "accepted.sqlite"
    result = {}
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as db:
        for var in ("TAVG", "PRCP"):
            sites = [
                sid
                for (sid,) in db.execute(
                    "SELECT station FROM observations JOIN stations ON stations.id=station "
                    "WHERE borough IS NOT NULL AND variable=? "
                    "GROUP BY station HAVING count(*)>=244",
                    (var,),
                )
            ]
            assert len(sites) == (3 if var == "TAVG" else 6)
            expected = dict(
                db.execute(
                    "SELECT date,avg(value) FROM observations WHERE variable=? "
                    "AND station IN (SELECT value FROM json_each(?)) GROUP BY date",
                    (var, json.dumps(sites)),
                )
            )
            for method, selection in [("mean", sites), ("mean", []), ("auto", [])]:
                q = Study(operation="summary", method=method, stations=selection, variable=var)
                report = weather.analyze(q, "W1", None)
                assert {s.id for s in report.stations} == set(sites)
                assert len(expected) == len(report.series[0].points) == len(DAYS)
                for p in report.series[0].points:
                    assert math.isclose(p.value, expected[p.date], abs_tol=1e-10)
            result[var] = {
                "sites": sites,
                "days": len(expected),
                "mean": sum(expected.values()) / len(expected),
            }
    return result


def check_expanded(grid: dict) -> list[dict]:
    """Compare all county days, weeks and denominators with the raw CSVs."""
    results = []
    for year, var in [
        (year, var) for year in range(START.year, END.year + 1) for var in ("TAVG", "PRCP")
    ]:
        days = [day for day in DAYS if day[:4] == str(year)]
        study = Study(
            operation="summary",
            method="grid",
            variable=var,
            by_borough=True,
            start=days[0],
            end_inclusive=days[-1],
        )
        daily = weather.analyze(study, "W1", None)
        weekly = weather.analyze(study.model_copy(update={"grain": "week"}), "W2", None)
        assert len(daily.series) == 5
        for series, row, chart in zip(daily.series, daily.rows, weekly.series, strict=True):
            area = series.label.split(" · ")[0]
            xs = [grid.get((area, d, var)) for d in days]
            assert [p.value for p in series.points] == [
                float(x) if x is not None else None for x in xs
            ]
            weeks = defaultdict(list)
            for day, value in zip(days, xs, strict=True):
                weeks[date.fromisoformat(day).isocalendar()[:2]].append(value)
            for (year_week, entries), point in zip(weeks.items(), chart.points, strict=True):
                assert date.fromisoformat(point.date).isocalendar()[:2] == year_week
                if len(entries) < 7 or None in entries:
                    assert point.value is None
                else:
                    expected = sum(entries) if var == "PRCP" else sum(entries) / 7
                    assert math.isclose(point.value, float(expected), abs_tol=1e-9)
            valid = [x for x in xs if x is not None]
            assert len(valid) == row.metrics["daily_n"]
            assert abs(row.metrics["daily_mean"] - float(sum(valid) / len(valid))) < 0.000051
            if var == "PRCP":
                assert abs(row.metrics["daily_sum_mm"] - float(sum(valid))) < 0.000051
            results.append(dict(area=area, year=year, var=var, n=len(valid)))
    return results


def main() -> None:
    if not __debug__:
        raise RuntimeError("Verification requires assertions")
    receipt = json.loads((ROOT / "accepted.json").read_text())
    for file, entry in receipt["sources"].items():
        payload = (RAW / file).read_bytes()
        assert (
            len(payload) == entry["bytes"]
            and hashlib.sha256(payload).hexdigest() == entry["sha256"]
        )
    with closing(sqlite3.connect((ROOT / "accepted.sqlite").as_uri() + "?mode=ro", uri=True)) as db:
        grid = check_grid(db)
        hours = check_hours(db)
    checks = check_summaries(grid) if not EDITION_KEY else check_expanded(grid)
    save(
        ROOT / "verified.json",
        dict(
            edition=weather.edition(),
            sources=len(receipt["sources"]),
            grid_cells=len(grid),
            hourly=hours,
            original_panels=check_original() if not EDITION_KEY else None,
            summaries=checks,
        ),
    )
    print(len(grid), "verified grid cells;", hours, ";", len(checks), "daily/weekly comparisons")


if __name__ == "__main__":
    main()
