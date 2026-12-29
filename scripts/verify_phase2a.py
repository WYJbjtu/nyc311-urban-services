"""Opt-in cross-checks: independent SQL, explicit ranks and centered sums; no service rows."""

import hashlib
import json
import math
import os
from collections import Counter, defaultdict
from datetime import date, timedelta
from uuid import uuid4

from sqlalchemy import Connection

from backend.app.ai import semantic, weather
from backend.app.ai.datasets import Study, StudyResult
from backend.app.ai.places import find_places
from backend.app.db.reader import Reader, create_pool
from backend.app.local_paths import DATA
from backend.app.schemas.geography import BOROUGHS

ROOT = DATA / "ai/phase2a"
HEAT = "HEAT/HOT WATER"
ROAD = "Street Condition"


def ranks(x: list[float]) -> list[float]:
    lookup = {}
    start = 1
    for key, n in sorted(Counter(x).items()):
        lookup[key] = start + (n - 1) / 2
        start += n
    return [lookup[v] for v in x]


def independent(x: list[float], y: list[float]) -> tuple[float, float]:
    dx = [v - sum(x) / len(x) for v in x]
    dy = [v - sum(y) / len(y) for v in y]
    cross = sum(a * b for a, b in zip(dx, dy, strict=True))
    xx = sum(a * a for a in dx)
    yy = sum(b * b for b in dy)
    return cross / math.sqrt(xx * yy), cross / xx


def district(c: Connection) -> list[dict]:
    rows = (
        c.exec_driver_sql("""
        SELECT administrative_area AS area, count(*) AS total,
          count(*) FILTER (WHERE category_label LIKE 'Noise%%') AS noise,
          count(*) FILTER (WHERE category_label='HEAT/HOT WATER') AS heat,
          count(*) FILTER (WHERE category_label='Noise - Street/Sidewalk') AS street,
          count(*) FILTER (WHERE category_label='Noise - Residential') AS residential,
          count(*) FILTER (WHERE category_label='UNSANITARY CONDITION') AS unsanitary,
          count(*) FILTER (WHERE category_label='Illegal Parking') AS parking
        FROM public.service_requests JOIN public.categories USING (category_id)
        WHERE created_at::date BETWEEN DATE '2025-01-01' AND DATE '2025-10-31'
        AND ((administrative_area='BRONX' AND community_board='04 BRONX')
            OR administrative_area='BROOKLYN') GROUP BY 1 ORDER BY 1
        """)
        .mappings()
        .all()
    )
    for row in rows:
        q = semantic.Query(
            boroughs=[row["area"]],
            districts=[204] if row["area"] == "BRONX" else [],
            group_by=["category"],
            top=10,
        )
        t = semantic.aggregate(c, q, "verify")
        assert t.total == row["total"] and t.coverage == "complete"
        for r in t.rows:
            k = {
                HEAT: "heat",
                "Noise - Street/Sidewalk": "street",
                "Noise - Residential": "residential",
                "Illegal Parking": "parking",
                "UNSANITARY CONDITION": "unsanitary",
            }.get(r.labels[0])
            if k:
                assert r.count == row[k] and r.base == row["total"]
    return [dict(r) for r in rows]


def direct(c: Connection, q: Study) -> weather.Counts:
    # Independent of semantic.collect: JOIN rather than category IN, DATE cast instead
    # of date_trunc, no date spine in SQL, verify an exact one-row-per-key mapping.
    group = "administrative_area" if q.by_borough else "''::text"
    where = "AND administrative_area='BRONX' AND community_board='04 BRONX'" if q.districts else ""
    assert q.boroughs in ([], ["BROOKLYN"], ["BRONX"]) and q.districts in ([], [204])
    assert q.categories and not (q.agencies or q.exclude)
    if q.boroughs:
        where += " AND administrative_area=ANY(%(areas)s)"
    rows = c.exec_driver_sql(
        f"""
        SELECT {group}, created_at::date, count(*)
        FROM public.service_requests JOIN public.categories USING(category_id)
        WHERE category_label=ANY(%(categories)s)
        AND created_at::date BETWEEN %(a)s AND %(b)s {where}
        GROUP BY 1,2""",
        dict(categories=q.categories, areas=q.boroughs, a=q.start, b=q.end_inclusive),
    ).all()
    counts = {(area, d): n for area, d, n in rows}
    assert len(counts) == len(rows)
    return counts


def audit(study: StudyResult, counts: weather.Counts) -> None:
    q = study.query
    missing = defaultdict(set)
    if q.operation == "sensitivity" and q.common_dates:
        # Intersection is per fixed complaint population, not across unrelated areas.
        for s in study.series:
            name = s.label.split(" · ")[0]
            missing[name].update(p.date for p in s.points if p.value is None)
    for i, series in enumerate(study.series):
        name = series.label.split(" · ")[0]
        label = name if q.by_borough else ""
        by_day = {date.fromisoformat(p.date): p for p in series.points}
        step = 7 if q.grain == "week" else 1
        for day, p in by_day.items():
            if (
                q.start <= day.isoformat()
                and (day + timedelta(days=step - 1)).isoformat() <= q.end_inclusive
            ):
                assert p.count == sum(
                    counts.get((label, day + timedelta(days=j)), 0) for j in range(step)
                )
            else:
                assert p.count is None and p.value is None
        assert set(series.fit_excluded_dates) == {
            p.date for p in series.points if p.value is not None and p.date in missing[name]
        }
        for lag in q.lags:
            xs, ys, dates = [], [], []
            for d, p in by_day.items():
                shifted = d + timedelta(days=step * lag)
                if p.value is None or shifted not in by_day or by_day[shifted].count is None:
                    continue
                if p.date in missing[name]:
                    continue
                dates.append(d)
                xs.append(p.value)
                ys.append(by_day[shifted].count)
            (row,) = [
                r.metrics
                for r in study.rows
                if r.series == i and r.lag == lag and "pearson" in r.metrics
            ]
            assert row["n"] == len(xs) <= len(by_day)
            r, slope = independent(xs, ys)
            rho, _ = independent(ranks(xs), ranks(ys))
            checks = {"pearson": r, "spearman": rho, "slope": slope}
            if step == 1:
                groups = [(d.month, d.isoweekday()) for d in dates]
                sizes = Counter(groups)
                consecutive = [
                    j for j in range(1, len(dates)) if (dates[j] - dates[j - 1]).days == 1
                ]
                diffs, centered = [], []
                for seq in (xs, ys):
                    totals = Counter()
                    for g, z in zip(groups, seq, strict=True):
                        totals[g] += z
                    centered.append(
                        [
                            z - totals[g] / sizes[g]
                            for g, z in zip(groups, seq, strict=True)
                            if sizes[g] > 1
                        ]
                    )
                    diffs.append([seq[j] - seq[j - 1] for j in consecutive])
                assert row["within_n"] == len(centered[0]) and row["change_n"] == len(consecutive)
                checks["within_month_weekday_r"] = independent(*centered)[0]
                checks["change_r"] = independent(*diffs)[0]
            for key, n in checks.items():
                assert abs(n - row[key]) <= 0.00000501
            if q.bins:
                buckets = [[] for _ in range(len(q.bins) + 1)]
                for x, y in zip(xs, ys, strict=True):
                    buckets[sum(x >= edge for edge in q.bins)].append(y)
                rows = [
                    row.metrics
                    for row in study.rows
                    if row.series == i and row.lag == lag and "mean_requests" in row.metrics
                ]
                for group, bucket in zip(rows, buckets, strict=True):
                    assert group["n"] == len(bucket)
                    if bucket:
                        assert abs(group["mean_requests"] - sum(bucket) / len(bucket)) <= 0.0005001
                    else:
                        assert group["mean_requests"] is None


def run(c: Connection) -> dict:
    semantic.verify(c)
    report = {"areas": district(c), "by_study": {}}
    (landmark,) = find_places("Yankee Stadium")
    assert landmark.district == 204
    combined = [HEAT, "Non-Residential Heat"]
    cases = {
        "city": Study(
            operation="association", categories=[HEAT], lags=[0, 1, 3, 7], bins=[0, 10, 20]
        ),
        "live_city": Study(operation="association", categories=combined, lags=[0, 1, 3, 7]),
        "live_local": Study(
            operation="association",
            categories=combined,
            boroughs=["BRONX"],
            districts=[204],
            lags=[0, 1, 3],
            bins=[0.1, 5],
        ),
        "live_boroughs": Study(
            operation="association", categories=combined, by_borough=True, lags=[0, 1, 2]
        ),
        "live_change_station": Study(
            operation="sensitivity", categories=combined, by_borough=True, lags=[0, 1, 2]
        ),
        "live_brooklyn": Study(
            operation="association",
            variable="PRCP",
            categories=[ROAD],
            boroughs=["BROOKLYN"],
            grain="week",
            lags=[0, 1],
        ),
        "boroughs": Study(operation="association", categories=[HEAT], by_borough=True),
        "city_stations": Study(operation="sensitivity", categories=[HEAT]),
        "stations": Study(operation="sensitivity", categories=[HEAT], include_external=True),
        "stadium": Study(operation="association", categories=[HEAT], districts=[204]),
        "rain": Study(
            operation="association",
            variable="PRCP",
            categories=[ROAD],
            lags=[0, 1, 2, 3],
            bins=[0.1, 5],
        ),
        "weekly": Study(
            operation="association", variable="PRCP", categories=[ROAD], grain="week", lags=[0, 1]
        ),
    }
    checked = {}
    for name, q in cases.items():
        signature = q.requests().key()
        if signature not in checked:
            counts = weather.counts(c, q)
            assert counts == direct(c, q)
            checked[signature] = counts
        counts = checked[signature]
        anchor = (landmark.lon, landmark.lat) if q.districts else None
        study = weather.analyze(q, "W1", counts, anchor)
        assert study.series
        audit(study, counts)
        if q.by_borough:
            assert {s.label.split(" · ")[0] for s in study.series} == set(BOROUGHS)
        if name == "city":
            # Direct, independent numeric reduction of the stored panel.
            import sqlite3
            from contextlib import closing

            with closing(sqlite3.connect(weather.STORE.as_uri() + "?mode=ro", uri=True)) as db:
                day_means = dict(
                    db.execute("""
                    SELECT date,avg(value) FROM observations o JOIN stations s ON s.id=o.station
                    WHERE borough IS NOT NULL AND variable='TAVG' GROUP BY date
                """)
                )
            assert all(math.isclose(day_means[p.date], p.value) for p in study.series[0].points)
            assert len(day_means) == 304
        report["by_study"][name] = dict(
            requests=sum(counts.values()),
            observed_station_days=sum(s.days[q.variable] for s in study.stations),
            **{
                k: v
                for k, v in study.public().items()
                if k not in {"station_days", "station_columns"}
            },
        )
    return report


def main() -> None:
    os.umask(0o077)
    pool = create_pool()
    try:
        with Reader(pool).snapshot() as c:
            report = run(c)
    finally:
        pool.dispose()
    ROOT.mkdir(parents=True, exist_ok=True)
    path = ROOT / ("verified-" + uuid4().hex[:10] + ".json")
    report["store_sha256"] = hashlib.sha256(weather.STORE.read_bytes()).hexdigest()
    with path.open("x") as f:
        json.dump(report, f, indent=2, ensure_ascii=False, allow_nan=False)
    print("Verified", path)


if __name__ == "__main__":
    main()
