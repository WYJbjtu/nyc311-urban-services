"""Opt-in independent audit of official ACS records, 311 aggregates and weather exposure."""

import csv
import hashlib
import json
import math
import os
import sqlite3
from collections import Counter, defaultdict
from contextlib import closing
from datetime import date, timedelta
from functools import cache
from pathlib import Path
from uuid import uuid4

from pyproj import Geod
from shapely.geometry import shape
from sqlalchemy import Connection

from backend.app.ai import profiles, semantic, weather
from backend.app.ai.datasets import Study
from backend.app.ai.places import find_places
from backend.app.db.reader import Reader, create_pool
from backend.app.local_paths import DATA, PROJECT

AI = DATA / "ai"
ACS = AI / "acs"
OUTPUT = AI / "phase2b/checks"
CITY = "3651000"
COUNTIES = {
    "BRONX": "36005",
    "BROOKLYN": "36047",
    "MANHATTAN": "36061",
    "QUEENS": "36081",
    "STATEN ISLAND": "36085",
}
DAYS = tuple((date(2025, 1, 1) + timedelta(days=i)).isoformat() for i in range(304))
HEAT = "HEAT/HOT WATER"
type Daily = dict[str, dict[str, tuple[int, int]]]
type Series = dict[str, float]
type Sites = dict[str, tuple[float, float, str | None]]
WEATHER = (AI / "weather/accepted.sqlite", AI / "weather-extra/accepted.sqlite")
type Records = dict[str, dict[str, tuple[int, int]]]
TABLES = "B01003 B01001 B19013 B25001 B25002 B25003 B25024 B25034 B25040 B25064 B25070".split()
SIZES = dict(zip(COUNTIES.values(), (361, 805, 310, 725, 126), strict=True))


def digest(path: Path) -> str:
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def direct(c: Connection) -> Daily:
    # Independent SQL, no semantic query builder, no complaint coordinates/identifiers.
    rows = c.exec_driver_sql("""
        SELECT administrative_area, created_at::date, count(*),
               count(*) FILTER (WHERE category_label='HEAT/HOT WATER')
        FROM public.service_requests JOIN public.categories USING (category_id)
        WHERE created_at::date BETWEEN DATE '2025-01-01' AND DATE '2025-10-31'
        GROUP BY 1,2
    """).all()
    series = defaultdict(dict)
    for area, when, n, heat in rows:
        day = when.isoformat()
        assert day not in series[area] and 0 <= heat <= n
        series[area][day] = n, heat
    assert set(series) == {*COUNTIES, "Unspecified"}
    assert all(sorted(days) == list(DAYS) for days in series.values())
    assert sum(n for days in series.values() for n, _ in days.values()) == 3_018_653
    return dict(series)


def totals(days: dict[str, tuple[int, int]]) -> tuple[int, int]:
    return sum(x for x, _ in days.values()), sum(y for _, y in days.values())


def category_controls(c: Connection, sql: Daily) -> dict:
    # Citi Field has no regular Community District. The Queens districts are separate
    # contexts on nearby sides, not a combined catchment or assignments of the stadium.
    records = c.exec_driver_sql("""
        SELECT administrative_area, category_label, count(*),
               CASE WHEN administrative_area='BRONX' AND community_board='04 BRONX'
                    THEN 'Bronx Community District 4'
                    WHEN administrative_area='QUEENS' AND community_board IN
                        ('03 QUEENS','04 QUEENS','07 QUEENS')
                    THEN 'Queens Community District ' || substr(community_board,2,1)
               END AS district
        FROM public.service_requests JOIN public.categories USING (category_id)
        WHERE created_at::date BETWEEN DATE '2025-01-01' AND DATE '2025-10-31'
          AND administrative_area IN ('BROOKLYN','QUEENS','BRONX')
        GROUP BY 1,2,4
    """)
    by_area = defaultdict(Counter)
    for area, category, n, district in records:
        by_area[area][category] += n
        if district:
            by_area[district][category] += n
    assert len(by_area) == 7
    for area in ("BROOKLYN", "QUEENS", "BRONX"):
        assert by_area[area].total() == totals(sql[area])[0]
    return {
        area: {"total": counts.total(), "leaders": counts.most_common(10)}
        for area, counts in by_area.items()
    }


def ranks(items: list[float]) -> list[float]:
    # Average ranks, including ties, without statistics.correlation(method="ranked").
    return [1 + sum(i < x for i in items) + (items.count(x) - 1) / 2 for x in items]


def correlation(xs: list[float], ys: list[float]) -> float:
    n = len(xs)
    assert n == len(ys) == 5
    cov = n * sum(x * y for x, y in zip(xs, ys, strict=True)) - sum(xs) * sum(ys)
    xx, yy = (n * sum(v**2 for v in seq) - sum(seq) ** 2 for seq in [xs, ys])
    return cov / math.sqrt(xx * yy)


def check(actual: float | None, expected: float, tolerance: float = 0) -> None:
    assert actual is not None and abs(expected - actual) <= tolerance, (actual, expected)


def raw_records() -> Records:
    # Independently match cells by their actual header name, not column position.
    data = defaultdict(dict)
    levels = {"050": 5, "140": 11, "160": 7}
    for table in TABLES:
        path = ACS / "raw" / f"acsdt5y2024-{table.lower()}.dat"
        receipt = json.loads(path.with_suffix(".dat.json").read_bytes())
        assert receipt["sha256"] == digest(path) and receipt["url"].endswith("/" + path.name)
        fields, *rows = path.read_text().splitlines()
        header = fields.split("|")
        keys = {k.replace("_E", "_") for k in header if k.startswith(table + "_E")}
        assert len(header) == 1 + 2 * len(keys)
        for row in rows:
            obs = dict(zip(header, row.split("|"), strict=True))
            level, geoid = obs["GEO_ID"].split("0000US")
            assert len(geoid) == levels[level] and geoid.isdecimal()
            assert geoid == CITY or geoid[:5] in SIZES
            for key in keys:
                assert key not in data[geoid]
                data[geoid][key] = (
                    int(obs[key.replace("_", "_E")]),
                    int(obs[key.replace("_", "_M")]),
                )
    assert Counter(g[:5] for g in data if len(g) == 11) == SIZES
    assert all(len(r) == 102 and r.keys() == data[CITY].keys() for r in data.values())
    # Independent totals across different approved tables; never apply to medians or MOEs.
    for row in data.values():
        assert row["B01001_001"] == row["B01003_001"]
        assert row["B25001_001"] == row["B25002_001"] == row["B25034_001"] == row["B25024_001"]
        assert row["B25002_002"] == row["B25003_001"] == row["B25040_001"]
        assert row["B25003_003"] == row["B25070_001"]
    for k in data[CITY]:
        if k in {"B19013_001", "B25064_001"}:
            continue
        assert data[CITY][k][0] == sum(data[g][k][0] for g in SIZES)
        for county in SIZES:
            tracts = (r for g, r in data.items() if len(g) == 11 and g.startswith(county))
            assert data[county][k][0] == sum(r[k][0] for r in tracts)
    return dict(data)


def expected(row: dict[str, tuple[int, int]]) -> dict:
    values = {}
    for key, variable in {
        "population": "B01003_001",
        "housing_units": "B25001_001",
        "occupied": "B25002_002",
        "rent": "B25064_001",
        "income": "B19013_001",
    }.items():
        estimate, moe = row[variable]
        assert estimate > 0 and (moe > 0 or (key == "population" and moe == -555555555))
        values[key] = estimate
        values[key + "_moe"] = moe if moe > 0 else None
    for metric, table, lines, base in [
        ("older_share", "B25034", [9, 10, 11], [1]),
        ("renter_share", "B25003", [3], [1]),
        ("burden_share", "B25070", [7, 8, 9, 10], range(2, 11)),
    ]:
        num, den = [[row[f"{table}_{i:03}"] for i in group] for group in (lines, base)]
        n, d = (sum(x for x, _ in group) for group in (num, den))
        vn, vd = (sum(m**2 for _, m in group) for group in (num, den))
        assert 0 < n < d
        if metric == "burden_share":
            assert d == row["B25070_001"][0] - row["B25070_011"][0]
        adjustment = (n / d) ** 2 * vd
        values[metric] = 100 * n / d
        values[metric + "_moe"] = (
            100 / d * math.sqrt(vn - adjustment if vn >= adjustment else vn + adjustment)
        )
        values[metric + "_num"] = n
        values[metric + "_base"] = d
    return values


@cache
def daily_weather(variable: str) -> tuple[Sites, dict[str, Series]]:
    series, sites = defaultdict(dict), {}
    unit = "degC" if variable == "TAVG" else "mm"
    for source in WEATHER:
        assert (
            digest(source) == json.loads(source.with_suffix(".json").read_bytes())["sqlite_sha256"]
        )
        with closing(sqlite3.connect(source.as_uri() + "?mode=ro", uri=True)) as db:
            for sid, lon, lat, area in db.execute("SELECT id,lon,lat,borough FROM stations"):
                assert sid not in sites
                sites[sid] = lon, lat, area
            for station, day, value, units in db.execute(
                "SELECT station,date,value,unit FROM observations WHERE variable=?", (variable,)
            ):
                assert units == unit and day in DAYS and day not in series[station]
                series[station][day] = value
    # All seven test locations have a complete station in range for each variable.
    return {sid: sites[sid] for sid, s in series.items() if len(s) == len(DAYS)}, dict(series)


@cache
def grid(variable: str) -> dict[str, Series]:
    # Check scaled county rows independently, discarding impossible month-end padding.
    source = WEATHER[1]
    readings = defaultdict(dict)
    unit = "degC" if variable == "TAVG" else "mm"
    with closing(sqlite3.connect(source.as_uri() + "?mode=ro", uri=True)) as db:
        for b, code, day, v, u in db.execute(
            "SELECT borough,fips,date,value,unit FROM area_daily WHERE variable=?", (variable,)
        ):
            assert u == unit and day not in readings[b] and code == COUNTIES[b]
            readings[b][day] = v
    for area, geoid in COUNTIES.items():
        assert sorted(readings[area]) == list(DAYS)
        for month in range(1, 11):
            filename = f"{geoid[2:]}-{variable.lower()}-2025{month:02}-cty-scaled.csv"
            cols = (source.parent / "raw" / filename).read_text().strip().split(",")
            assert cols[1] == "30" + geoid[2:] and cols[3:6] == ["2025", f"{month:02}", variable]
            for day in DAYS:
                if int(day[5:7]) == month:
                    check(readings[area][day], float(cols[5 + int(day[-2:])]))
    q = Study(operation="summary", variable=variable, method="grid", by_borough=True)
    result = weather.analyze(q, "W1", None)
    assert len(result.series) == 5 and not result.stations
    for s in result.series:
        area = s.label.partition(" · ")[0]
        assert s.method == "grid" and not s.members and len(s.points) == 304
        assert all(not p.ids and p.contributors == 0 for p in s.points)
        assert {p.date: p.value for p in s.points} == readings[area]
    return dict(readings)


def supplemental() -> dict:
    # Compare each supplementary station on its own usable days, not a common-date sample.
    source = WEATHER[1]
    with closing(sqlite3.connect(source.as_uri() + "?mode=ro", uri=True)) as db:
        stations = dict(db.execute("SELECT id,network FROM stations"))
    q = Study(operation="compare", stations=sorted(stations), min_coverage=0, common_dates=False)
    result = weather.analyze(q, "W1", None)
    assert {s.id: s.network for s in result.stations} == stations
    records = daily_weather("TAVG")[1]
    counts = {}
    for s in result.series:
        (m,) = s.members
        data = records[m.id]
        assert {p.date: p.value for p in s.points if p.value is not None} == data
        assert s.period["daily_n"] == len(data)
        check(s.period["daily_mean"], math.fsum(data.values()) / len(data), 0.0000501)
        counts[m.id] = len(data)
    assert counts.keys() == stations.keys()
    return counts


def panel(variable: str) -> tuple[dict, dict[str, Series]]:
    sites, records = daily_weather(variable)
    path = PROJECT / "frontend/public/geography/nyc-districts.geojson"
    centers = {
        f["properties"]["borough"]: shape(f["geometry"]).centroid.coords[0]
        for f in json.loads(path.read_bytes())["features"]
        if not f["properties"]["district"]
    }
    q = Study(operation="summary", variable=variable, by_borough=True)
    result = weather.analyze(q, "W1", None)
    assert len(result.series) == len(centers) == 5 and result.distance_origin == "borough_centroid"
    weekly = weather.analyze(q.model_copy(update={"grain": "week"}), "W2", None)
    week_stats = {row.label.partition(" · ")[0]: row.metrics for row in weekly.rows}
    samples = {s.label.partition(" · ")[0]: s for s in result.series}
    assert samples.keys() == COUNTIES.keys()
    for name in ("Citi Field", "Yankee Stadium"):
        (place,) = find_places(name)
        centers[name] = place.lon, place.lat
        q = Study(
            operation="summary",
            variable=variable,
            boroughs=[place.borough],
            districts=[place.district] if place.district else [],
        )
        observed = weather.analyze(q, "W1", None, centers[name])
        assert observed.distance_origin == "landmark"
        (samples[name],) = observed.series
    summary, daily = {}, {}
    geod = Geod(ellps="WGS84")
    for area, series in samples.items():
        distances = {
            sid: geod.inv(*centers[area], lon, lat)[2] / 1000
            for sid, (lon, lat, _) in sites.items()
        }
        local = {sid for sid, (_, _, b) in sites.items() if b == area}
        panel_ids = local or {min(distances, key=distances.get)}
        assert {m.id for m in series.members} == panel_ids
        assert len(panel_ids) == len(series.members)
        if not local:
            assert series.method == "proxy" and max(distances[m] for m in panel_ids) <= 30
        for m in series.members:
            check(m.distance_km, distances[m.id], 0.000501)
        assert [point.date for point in series.points] == list(DAYS)
        values = {}
        for p in series.points:
            by_site = {s: records[s][p.date] for s in panel_ids if p.date in records[s]}
            assert p.contributors == len(by_site) and set(p.ids) == set(by_site)
            if len(by_site) * 5 < 4 * len(panel_ids):
                assert p.value is None
            else:
                values[p.date] = math.fsum(by_site.values()) / len(by_site)
                check(p.value, values[p.date], 1e-10)
        daily[area] = values
        for stats in [series.period, week_stats[area]] if area in COUNTIES else [series.period]:
            assert stats["calendar_days"] == 304 and stats["daily_n"] == len(values)
            assert stats["missing_days"] == 304 - len(values)
            check(stats["daily_mean"], math.fsum(values.values()) / len(values), 0.0000501)
            if variable == "PRCP":
                check(stats["daily_sum_mm"], math.fsum(values.values()), 0.0000501)
        if area in COUNTIES:
            w = week_stats[area]
            assert w["partial_weeks"] == 2 and w["edge_days"] == 10
            complete = sum(all(d in values for d in DAYS[i : i + 7]) for i in range(5, 299, 7))
            assert w["n"] == complete and w["gaps"] == 42 - complete
        summary[area] = {
            "station_distances_km": {sid: round(distances[sid], 3) for sid in panel_ids},
            "days": len(values),
            "mean_C" if variable == "TAVG" else "sum_mm": math.fsum(values.values())
            / (len(values) if variable == "TAVG" else 1),
        }
    return summary, daily


def audit_cdta(data: Records) -> dict:
    path = AI / "acs-geo/raw/equiv.csv"
    with path.open() as stream:
        records = list(csv.DictReader(stream))
    tracts = {g for g in data if len(g) == 11}
    assert len(records) == len(tracts) and {r["geoid"] for r in records} == tracts
    ids = [r["geoid"] for r in records if r["cdtacode"] == "BX04"]
    local, county = profiles.analyze(
        profiles.Profile(districts=[204], metrics=["housing_units", "older_share", "rent"]),
        "A1",
        None,
    ).rows
    assert "BX04" in local.label and "rent" not in local.metrics
    assert county.borough == "BRONX" and county.metrics["rent"] == data["36005"]["B25064_001"][0]
    units = [data[g]["B25001_001"] for g in ids]
    older = [data[g][f"B25034_{i:03}"][0] for g in ids for i in (9, 10, 11)]
    base = sum(x for x, _ in units)
    check(local.metrics["housing_units"], base)
    check(local.metrics["housing_units_moe"], math.sqrt(sum(m * m for _, m in units)), 1e-9)
    check(local.metrics["older_share"], 100 * sum(older) / base, 1e-9)
    return {
        "tracts": len(ids),
        "context": local.metrics,
        "rent_county_only": county.metrics["rent"],
    }


def audit_rates(
    c: Connection, sql: Daily, baselines: dict, temperatures: dict[str, Series]
) -> dict:
    metrics = [
        "population",
        "housing_units",
        "occupied",
        "older_share",
        "renter_share",
        "burden_share",
        "rent",
        "income",
    ]
    cases = {
        "all": profiles.Profile(metrics=metrics, denominator="population"),
        "all_per_unit": profiles.Profile(denominator="housing_units"),
        "heat_per_unit": profiles.Profile(denominator="housing_units", categories=[HEAT]),
        "heat": profiles.Profile(
            denominator="occupied", categories=[HEAT], associate="older_share"
        ),
        "cold": profiles.Profile(
            denominator="occupied",
            categories=[HEAT],
            associate="older_share",
            exposure={"below": 10},
        ),
        "grid": profiles.Profile(
            denominator="occupied",
            categories=[HEAT],
            associate="older_share",
            exposure={"below": 10, "method": "grid"},
        ),
        "common_station": profiles.Profile(
            denominator="occupied",
            categories=[HEAT],
            associate="older_share",
            exposure={"below": 10, "stations": ["USW00094728"]},
        ),
    }
    by_scope, comparisons = {}, {}
    central = daily_weather("TAVG")[1]["USW00094728"]
    for name, q in cases.items():
        signature = q.study().requests().key()
        j = int(bool(q.categories))
        if signature not in by_scope:
            actual = profiles.counts(c, q)
            independent = {
                (area, date.fromisoformat(day)): counts[j]
                for area in COUNTIES
                for day, counts in sql[area].items()
                if counts[j]
            }
            assert {k: v for k, v in actual.items() if v} == independent
            by_scope[signature] = actual
        product = profiles.analyze(q, "A1", by_scope[signature])
        rows = {r.borough: r.metrics for r in product.rows if r.borough}
        assert rows.keys() == COUNTIES.keys() and len(product.rows) == 5 + bool(q.associate)
        computed = {}
        for area, observed in rows.items():
            base = baselines[area]
            for k, v in base.items():
                if name == "all" or k in observed:
                    if v is None:
                        assert observed[k] is None
                    else:
                        check(observed[k], v, 1e-9)
            if q.exposure:
                weather_days = {
                    "cold": temperatures[area],
                    "common_station": central,
                    "grid": grid("TAVG")[area],
                }[name]
                selected = [day for day in DAYS if day in weather_days and weather_days[day] < 10]
            else:
                selected = DAYS
            count = sum(sql[area][day][j] for day in selected)
            rate = 1000 * count / base[q.denominator]
            result = {"count": count, "rate": rate}
            if q.exposure:
                result.update(
                    weather_days=len(weather_days),
                    selected_days=len(selected),
                    weather_mean=math.fsum(weather_days[d] for d in selected) / len(selected),
                    rate_per_day=rate / len(selected),
                )
            computed[area] = result
        for area, values in computed.items():
            for rank, key in [("raw_rank", "count"), ("rate_rank", "rate")]:
                values[rank] = (
                    sorted((r[key] for r in computed.values()), reverse=True).index(values[key]) + 1
                )
            for k, v in values.items():
                check(rows[area][k], v, 1e-9)
        if q.associate:
            xs = [baselines[a]["older_share"] for a in COUNTIES]
            ys = [computed[a]["rate_per_day" if q.exposure else "rate"] for a in COUNTIES]
            association = {
                "pearson": correlation(xs, ys),
                "spearman": correlation(ranks(xs), ranks(ys)),
                "n": 5,
            }
            for k, v in association.items():
                check(product.rows[-1].metrics[k], v, 0.00000501)
            computed["association"] = association
        comparisons[name] = computed
    q = profiles.Profile(citywide=True, denominator="population", metrics=metrics)
    (city,) = profiles.analyze(q, "A1", profiles.counts(c, q)).rows
    n = sum(totals(d)[0] for d in sql.values())
    check(city.metrics["count"], n)
    check(city.metrics["rate"], 1000 * n / baselines["NYC"]["population"], 1e-9)
    for k, v in baselines["NYC"].items():
        if v is not None:
            check(city.metrics[k], v, 1e-9)
    comparisons["NYC"] = {"count": n, "rate": 1000 * n / baselines["NYC"]["population"]}
    return comparisons


def audit_storage(data: Records) -> dict:
    path = ACS / "accepted.sqlite"
    sha = digest(path)
    assert sha == json.loads((ACS / "accepted.json").read_bytes())["sqlite_sha256"]
    count, flagged = 0, Counter()
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as db:
        fields = (
            "geoid,variable,estimate,moe,estimate_annotation,moe_annotation,raw_estimate,raw_moe"
        )
        rows = db.execute(f"SELECT {fields} FROM estimates ORDER BY geoid,variable")
        for g in sorted(data):
            for key, (n, m) in sorted(data[g].items()):
                item = next(rows)
                assert item[:2] == (g, key) and item[-2:] == (str(n), str(m))
                if m == -555555555:
                    assert item[2:6] == (n, None, None, "*****") and n > 0
                    flagged["controlled"] += 1
                elif m == -333333333:
                    assert item[2:6] == (None, None, "median+", "***")
                    assert (key, n) in {("B25064_001", 3501), ("B19013_001", 250001)}
                    flagged["upper_open"] += 1
                elif n == -666666666:
                    assert item[2:6] == (None, None, "-", "**") and m == -222222222
                    flagged["insufficient"] += 1
                else:
                    assert n >= 0 and m >= 0 and item[2:6] == (n, m, None, None)
                count += 1
        assert next(rows, None) is None
        with (ACS / "raw/ACS20245YR_Table_Shells.txt").open() as stream:
            shells = {r["Unique ID"]: r for r in csv.DictReader(stream, delimiter="|")}
        assert shells.keys() == data[CITY].keys()
        metadata = db.execute("SELECT variable,label,universe,additive FROM variables").fetchall()
        assert len(metadata) == len(shells)
        for k, label, universe, additive in metadata:
            assert label.endswith(shells[k]["Label"]) and universe == shells[k]["Universe"]
            assert additive == (k not in {"B25064_001", "B19013_001"})
    return {"sha256": sha, "cells": count, "flags": flagged, "tracts": SIZES}


def main() -> None:
    if not __debug__:
        raise SystemExit("Assertions required; do not use -O")
    os.umask(0o077)
    data = raw_records()
    report = {"storage": audit_storage(data), "BX04": audit_cdta(data)}
    baselines = {name: expected(data[code]) for name, code in {**COUNTIES, "NYC": CITY}.items()}
    report["ACS"] = baselines
    report["TAVG"], temperatures = panel("TAVG")
    report["PRCP"], _ = panel("PRCP")
    report["weather_sha256"] = {path.parent.name: digest(path) for path in WEATHER}
    report["supplemental_days"] = supplemental()
    report["county_grid"] = {
        v: {
            area: math.fsum(s.values()) / (len(s) if v == "TAVG" else 1)
            for area, s in grid(v).items()
        }
        for v in ("TAVG", "PRCP")
    }
    pool = create_pool()
    try:
        with Reader(pool).snapshot() as c:
            semantic.verify(c)
            sql = direct(c)
            report["all_and_heat"] = {area: totals(series) for area, series in sql.items()}
            report["categories"] = category_controls(c, sql)
            report["rates"] = audit_rates(c, sql, baselines, temperatures)
    finally:
        pool.dispose()
    OUTPUT.mkdir(parents=True, exist_ok=True)
    path = OUTPUT / f"verified-{uuid4().hex[:10]}.json"
    with path.open("x") as stream:
        json.dump(report, stream, indent=2, sort_keys=True, allow_nan=False)
    print("Verified", path)


if __name__ == "__main__":
    main()
