"""Build and independently check the immutable historical transit image."""

import csv
import gzip
import json
from collections import Counter, defaultdict
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

import duckdb

from scripts.transit_history_sources import (
    BUS,
    COLUMNS,
    DAILY,
    FIRST,
    HOURLY,
    MONTHLY,
    SUBWAY,
    months,
    validate,
)

GRAINS = {
    DAILY: "date,mode",
    MONTHLY: "month,agency",
    "r7qk-6tcy": "month,division,line,period",
    "8mkn-d32t": "month,borough,trip_type,route_id,period",
    "g937-7k7c": "month,division,line,day_type,reporting_category",
    "ereg-mcvp": "month,division,line,day_type,category",
    "f6rf-2a3t": "month,division,line,day_type",
    "6kq9-5ikh": "month,branch_line",
    "83hw-i6xw": "month,branch_line",
    "fccm-griq": "month,day_time",
    SUBWAY: "transit_timestamp,transit_mode,station_complex_id",
    BUS: "transit_timestamp,bus_route",
}
NOTES = {
    DAILY: "Preliminary daily estimates; subject to reconciliation. Traffic is not ridership.",
    MONTHLY: "Monthly reporting series, not sums of preliminary daily figures.",
    "r7qk-6tcy": "Estimated unlinked rider trips; peak and off-peak separately.",
    "8mkn-d32t": "Customer journey performance by bus route, service type and period.",
    "g937-7k7c": "Delay-causing incidents, not delayed train counts.",
    "ereg-mcvp": "Unplanned incidents delaying at least 50 trains. Unassigned lines retained.",
    "f6rf-2a3t": "Terminal train performance; not passenger journeys.",
    "6kq9-5ikh": "LIRR destination arrivals within 5 minutes 59 seconds.",
    "83hw-i6xw": "Metro-North destination arrivals within 5 minutes 59 seconds.",
    "fccm-griq": "Staten Island Railway; separate series including and excluding ferry holds.",
    SUBWAY: "Hourly entries. Transfers already included. Late transactions may revise estimates.",
    BUS: "Hourly boardings. Transfers already included. No operator field; Q52/Q53 combined.",
}
CHECKS = {
    "r7qk-6tcy": """num_passengers <= 0 OR customer_journey_time NOT BETWEEN 0 AND 1
      OR abs(customer_journey_time-(1-over_five_mins/num_passengers)) > 1e-7
      OR abs(over_five_mins_perc-over_five_mins/num_passengers) > 1e-7
      OR abs(additional_platform_time-total_apt/num_passengers) > 1e-7
      OR abs(additional_train_time-total_att/num_passengers) > 1e-7""",
    "8mkn-d32t": "customer_journey_time NOT BETWEEN 0 AND 1 OR number_of_customers <= 0",
    "f6rf-2a3t": """num_sched_trips <= 0 OR terminal_on_time_performance NOT BETWEEN 0 AND 1
        OR abs(terminal_on_time_performance-num_on_time_trips/num_sched_trips) > 1e-7""",
    "g937-7k7c": "incidents<0",
    "ereg-mcvp": "count<0",
    "6kq9-5ikh": "otp NOT BETWEEN 0 AND 1",
    "83hw-i6xw": "otp NOT BETWEEN 0 AND 1",
    "fccm-griq": """scheduled_trips<=0
        OR abs(on_time_performance-on_time_trips/scheduled_trips)>0.000501
        OR abs(on_time_performance_with-on_time_trips_with_boat/scheduled_trips)>0.000501""",
    DAILY: "count<0",
    MONTHLY: "ridership<0",
}


def require(ok: bool, reason: str) -> None:
    if not ok:
        raise ValueError(reason)


def read(path: Path) -> dict:
    return json.loads(path.read_bytes())


def load(db: duckdb.DuckDBPyConnection, folder: Path, source: str, partitions: list[str]) -> None:
    info = read(folder / f"{source}.json")
    validate(source, info)
    if source in HOURLY:
        schema = dict.fromkeys(GRAINS[source].split(","), "VARCHAR")
        schema["transit_timestamp"] = "TIMESTAMP"
        schema.update(ridership="BIGINT", transfers="BIGINT", raw_rows="BIGINT")
    else:
        types = {
            "text": "VARCHAR",
            "number": "BIGINT" if source == DAILY else "DOUBLE",
            "calendar_date": "DATE",
        }
        schema = {c["fieldName"]: types[c["dataTypeName"]] for c in info["columns"]}
    files = [str(folder / f"{source}-{key}.csv.gz") for key in partitions]
    for file in files:
        with gzip.open(file, "rt", newline="") as raw:
            require(next(csv.reader(raw)) == list(schema), f"{source} response schema changed")
    # Date-only columns are midnight local labels, not UTC instants. Do not shift DST.
    # DuckDB would otherwise silently round a revised, fractional count to an integer.
    fields = ",".join(
        f'''CASE WHEN "{name}"::double != trunc("{name}"::double)
            THEN error('unexpected fractional count') ELSE "{name}"::BIGINT END AS "{name}"'''
        if kind == "BIGINT"
        else f'"{name}"::{kind} AS "{name}"'
        for name, kind in schema.items()
    )
    db.execute(
        f'''CREATE TABLE "{source}" AS SELECT {fields} FROM read_csv(?,
        header=true,all_varchar=true,parallel=false,strict_mode=true)''',
        [files],
    )
    if source == SUBWAY:
        db.execute(
            """CREATE TABLE station_reference AS SELECT station_complex_id,transit_mode,
            station_complex,borough,latitude::DOUBLE AS latitude,longitude::DOUBLE AS longitude,
            first_seen::DATE AS first_seen,last_seen::DATE AS last_seen
            FROM read_csv(?,header=true,all_varchar=true)""",
            [str(folder / f"{SUBWAY}-stations.csv.gz")],
        )


def verify_small(db: duckdb.DuckDBPyConnection, folder: Path, source: str, last: date) -> dict:
    # Independent source count by period vs separate Python CSV parse vs the typed table.
    key = COLUMNS[source].split()[0]
    with gzip.open(folder / f"{source}-check.csv.gz", "rt", newline="") as f:
        expected = {r[key][:10]: int(r["raw_rows"]) for r in csv.DictReader(f)}
    with gzip.open(folder / f"{source}-rows.csv.gz", "rt", newline="") as f:
        seen = Counter(r[key][:10] for r in csv.DictReader(f))
    actual = {
        str(d): n
        for d, n in db.execute(f'SELECT {key},count(*) FROM "{source}" GROUP BY 1').fetchall()
    }
    require(
        expected == seen == actual and 0 < sum(seen.values()) < 1_000_000, f"{source} truncated"
    )
    periods = (
        [FIRST + timedelta(days=n) for n in range((last - FIRST).days + 1)]
        if source == DAILY
        else months(last)
    )
    require(set(expected) == set(map(str, periods)), f"{source} missing observation periods")
    counts = db.execute(f'''SELECT count(*),count(distinct ({GRAINS[source]})),
        count(*) filter(where {CHECKS[source]}) FROM "{source}"''').fetchone()
    require(counts[0] == counts[1] and counts[2] == 0, f"{source} duplicate or invalid metric")
    evidence = {"periods": len(expected), "rows": counts[0], "raw_rows": counts[0]}
    if source == MONTHLY:
        # Use the agency's own monthly series, not estimated next-day counts.
        with gzip.open(folder / f"{source}-rows.csv.gz", "rt", newline="") as f:
            subway = {
                r["month"][:10]: float(r["ridership"])
                for r in csv.DictReader(f)
                if r["agency"] == "Subway" and r["ridership"]
            }
        pairs = []
        for stamp, current in sorted(subway.items()):
            previous = str(int(stamp[:4]) - 1) + stamp[4:]
            if previous in subway and subway[previous] > 0:
                prior = subway[previous]
                pairs.append(
                    {
                        "month": stamp,
                        "value": current,
                        "prior": prior,
                        "change_pct": (current / prior - 1) * 100,
                    }
                )
        evidence["subway_yoy"] = pairs
    return evidence


def check_fares(db: duckdb.DuckDBPyConnection, folder: Path, source: str, last: date) -> dict:
    keys = GRAINS[source].split(",")[1:]
    expected = defaultdict(lambda: [0, 0, 0])
    with gzip.open(folder / f"{source}-sample.csv.gz", "rt", newline="") as f:
        for row in csv.DictReader(f):
            entry = expected[tuple(row[k] for k in keys)]
            entry[0] += float(row["ridership"])
            entry[1] += float(row["transfers"])
            entry[2] += 1
    stamp = f"{last} 08:00:00"
    rows = db.execute(
        f'''SELECT {",".join(keys)},ridership,transfers,raw_rows FROM "{source}"
        WHERE transit_timestamp=?''',
        [stamp],
    ).fetchall()
    require(
        bool(rows) and {r[:-3]: list(r[-3:]) for r in rows} == expected,
        f"{source} raw fare aggregation mismatch",
    )
    return dict(
        timestamp=stamp,
        groups=len(rows),
        raw_rows=sum(r[-1] for r in rows),
        ridership=sum(r[-3] for r in rows),
        transfers=sum(r[-2] for r in rows),
    )


def verify_hourly(
    db: duckdb.DuckDBPyConnection,
    folder: Path,
    source: str,
    partitions: list[str],
    last: date,
    raw: int,
) -> dict:
    expected = [str(d)[:7] for d in months(last)]
    require(
        set(partitions) <= set(expected) and expected[-1] in partitions, "invalid month selection"
    )
    rows = raw_rows = anomalies = 0
    missing_dates = []
    missing_identity = " OR ".join(f"{field} IS NULL" for field in GRAINS[source].split(","))
    if source == SUBWAY:
        result = db.execute(
            """SELECT count(*), count(*) FILTER(WHERE station_complex_id IS NULL
            OR transit_mode IS NULL OR station_complex IS NULL OR first_seen IS NULL
            OR last_seen IS NULL OR first_seen>last_seen OR first_seen<? OR last_seen>?
            OR latitude NOT BETWEEN -90 AND 90 OR longitude NOT BETWEEN -180 AND 180)
            FROM station_reference""",
            [last.replace(day=1), last],
        ).fetchone()
        require(0 < result[0] < 1_000_000 and not result[1], "invalid monthly station reference")
    for part in partitions:
        start = date.fromisoformat(part + "-01")
        end = min((start + timedelta(days=32)).replace(day=1), last + timedelta(days=1))
        obs = db.execute(
            f'''SELECT count(*),count(distinct ({GRAINS[source]})),sum(raw_rows),
          count(*) filter(where {missing_identity} or ridership<0
            or ridership is null or transfers is null
            or raw_rows is null or raw_rows<1
            or date_trunc('hour',transit_timestamp)!=transit_timestamp),
          count(*) filter(where transfers<0 or transfers>ridership),
          list(distinct transit_timestamp::date)
          FROM "{source}" WHERE transit_timestamp>=? AND transit_timestamp<?''',
            [start, end],
        ).fetchone()
        require(
            0 < obs[0] == obs[1] < 1_000_000 and not obs[3], f"{source} invalid group in {part}"
        )
        rows += obs[0]
        raw_rows += obs[2]
        anomalies += obs[4]
        days = {start + timedelta(days=n) for n in range((end - start).days)}
        missing_dates += sorted(map(str, days - set(obs[5])))
    require(
        rows == db.execute(f'SELECT count(*) FROM "{source}"').fetchone()[0], "partition leakage"
    )
    missing = sorted(set(expected) - set(partitions))
    require(raw_rows < raw if missing else raw_rows == raw, f"{source} source row count mismatch")
    return dict(
        rows=rows,
        raw_rows=raw_rows,
        missing_months=missing,
        missing_dates=missing_dates,
        transfer_exceptions=anomalies,
        spot_check=check_fares(db, folder, source, last),
    )


def inspect(
    db: duckdb.DuckDBPyConnection, folder: Path, source: str, parts: list[str]
) -> tuple[dict, dict]:
    info = read(folder / f"{source}.json")
    profile = info["columns"][0]["cachedContents"]
    last = date.fromisoformat(profile["largest"][:10])
    raw = int(profile["count"])
    notes = [NOTES[source]]
    if source in HOURLY:
        verified = verify_hourly(db, folder, source, parts, last, raw)
        first = parts[0] + "-01"
        if verified["missing_months"]:
            notes.append(
                "Partial coverage; missing months: " + ", ".join(verified["missing_months"])
            )
        if verified["missing_dates"]:
            notes.append("Missing dates: " + ", ".join(verified["missing_dates"]))
        if verified["transfer_exceptions"]:
            notes.append(f"Source transfer exceptions retained: {verified['transfer_exceptions']}")
    else:
        verified = verify_small(db, folder, source, last)
        first = str(FIRST)
    receipts = [read(folder / f"{source}-{p}.json") for p in parts]
    published = datetime.fromtimestamp(info["rowsUpdatedAt"], UTC).isoformat()
    verified.update(
        source_rows=raw,
        received=sum(r["received"] for r in receipts),
        seconds=sum(r["seconds"] for r in receipts),
    )
    return dict(
        id=source,
        name=info["name"],
        first=first,
        last=str(last),
        rows=verified["rows"],
        raw_rows=verified["raw_rows"],
        acquired=max(r["acquired"] for r in receipts),
        published=published,
        bytes=sum(r["bytes"] for r in receipts),
        notes=notes,
    ), verified
