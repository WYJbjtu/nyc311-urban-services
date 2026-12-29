"""Audit the complete static network, independent of routing code or the host timezone."""

from collections import Counter, defaultdict
from contextlib import closing
from datetime import date, timedelta
from pathlib import Path

import duckdb

from scripts.transit_sources import FEEDS, REFS


def require(ok: bool, reason: str) -> None:
    if not ok:
        raise ValueError(f"Transit validation failed: {reason}")


def coverage(db: duckdb.DuckDBPyConnection) -> dict[str, dict[str, int]]:
    """Count trips actually scheduled per day, including exception-only rail services."""
    dates: dict[tuple[str, str], set[date]] = defaultdict(set)
    rows = db.execute("""SELECT feed,service_id,start_date,end_date,monday,tuesday,
        wednesday,thursday,friday,saturday,sunday FROM calendar""").fetchall()
    for feed, service, first, last, *week in rows:
        day, end = date.fromisoformat(first), date.fromisoformat(last)
        require(day <= end and set(week) <= {"1", "0"}, "invalid calendar")
        while day <= end:
            if week[day.weekday()] == "1":
                dates[feed, service].add(day)
            day += timedelta(days=1)
    for feed, service, stamp, kind in db.execute(
        "SELECT feed,service_id,date,exception_type FROM calendar_dates"
    ).fetchall():
        require(kind in {"1", "2"}, "unknown calendar exception")
        active = dates[feed, service]
        (active.add if kind == "1" else active.discard)(date.fromisoformat(stamp))
    result: dict[str, Counter[str]] = defaultdict(Counter)
    for feed, service, total in db.execute(
        "SELECT feed,service_id,count(*) FROM trips GROUP BY ALL"
    ).fetchall():
        for day in dates[feed, service]:
            result[feed][day.isoformat()] += total
    return {feed: dict(sorted(days.items())) for feed, days in result.items()}


def validate(db: duckdb.DuckDBPyConnection) -> dict:
    def reject(label: str, sql: str, params: tuple = ()) -> None:
        row = db.execute(f"SELECT * FROM ({sql}) LIMIT 1", params).fetchone()
        require(row is None, f"{label}: {row}")

    keys = {
        "stops": "stop_id",
        "routes": "route_id",
        "trips": "trip_id",
        "calendar": "service_id",
        "calendar_dates": "service_id,date",
        "shapes": "shape_id,shape_pt_sequence",
        "stations": "gtfs_stop_id",
        "complexes": "complex_id",
        "feed_info": "feed_publisher_name",
    }
    for table, columns in keys.items():
        nulls = " OR ".join(f"{c} IS NULL" for c in columns.split(","))
        reject(
            f"{table} key",
            f"SELECT feed,{columns} FROM {table} GROUP BY ALL HAVING count(*)>1 OR {nulls}",
        )
    for source, target, key in [
        ("trips", "routes", "route_id"),
        ("trips", "shapes", "shape_id"),
        ("stop_times", "trips", "trip_id"),
        ("stop_times", "stops", "stop_id"),
        ("trips", "stop_times", "trip_id"),
        ("routes", "agency", "agency_id"),
        ("frequencies", "trips", "trip_id"),
    ]:
        reject(
            f"{source} → {target}",
            f"SELECT feed,{key} FROM {source} ANTI JOIN {target} "
            f"USING(feed,{key}) WHERE {key} IS NOT NULL",
        )
    reject(
        "service",
        """SELECT feed,trip_id FROM trips ANTI JOIN (
        SELECT feed,service_id FROM calendar UNION
        SELECT feed,service_id FROM calendar_dates WHERE exception_type='1'
    ) USING(feed,service_id)""",
    )
    reject("missing route", "SELECT feed,trip_id FROM trips WHERE route_id IS NULL")
    reject(
        "timezone",
        "SELECT feed FROM agency WHERE agency_timezone IS DISTINCT FROM 'America/New_York'",
    )
    reject(
        "station hierarchy",
        """SELECT feed,stop_id FROM stops ANTI JOIN (
        SELECT feed,stop_id parent_station FROM stops WHERE location_type='1')
        USING(feed,parent_station) WHERE parent_station IS NOT NULL""",
    )
    for table, lat, lon in [
        ("stops", "stop_lat", "stop_lon"),
        ("shapes", "shape_pt_lat", "shape_pt_lon"),
        ("stations", "gtfs_latitude", "gtfs_longitude"),
        ("entrances", "entrance_latitude", "entrance_longitude"),
    ]:
        reject(
            table + " coordinates",
            f"SELECT {lat},{lon} FROM {table} WHERE "
            f"({lat}::double BETWEEN 40 AND 43 AND {lon}::double BETWEEN -75 AND -71) IS NOT TRUE",
        )
    reject(
        "station references",
        """SELECT gtfs_stop_id FROM stations ANTI JOIN stops
        ON gtfs_stop_id=stop_id AND stops.feed='subway' AND location_type='1'""",
    )
    reject(
        "complex references",
        "SELECT complex_id FROM complexes ANTI JOIN stations USING(complex_id)",
    )
    reject(
        "entrance references",
        """SELECT id FROM (SELECT unnest(string_split(gtfs_stop_id,';'))
        AS id FROM entrances) e ANTI JOIN stations ON gtfs_stop_id=trim(id)""",
    )
    for direction in ("from", "to"):
        for kind in ("stop", "trip", "route"):
            ref = f"{direction}_{kind}_id"
            reject(
                f"transfer {ref}",
                f"SELECT feed,{ref} FROM transfers t ANTI JOIN "
                f"(SELECT feed,{kind}_id AS {ref} FROM {kind}s) USING(feed,{ref}) "
                f"WHERE {ref} IS NOT NULL",
            )
    reject(
        "transfer rule",
        """SELECT feed FROM transfers WHERE from_stop_id IS NULL
        OR to_stop_id IS NULL OR transfer_type IS NULL OR transfer_type NOT IN ('0','1','2','3')
        OR (transfer_type='2' AND coalesce(min_transfer_time::int,-1)<0)""",
    )
    reject(
        "frequency",
        """SELECT feed FROM frequencies WHERE
        (start_time < end_time AND headway_secs::int>0 AND coalesce(exact_times,'0') IN ('0','1'))
        IS NOT TRUE""",
    )
    reject(
        "shape points",
        """SELECT feed,shape_id FROM shapes SEMI JOIN trips USING(feed,shape_id)
        GROUP BY ALL HAVING count(*)<2 OR min(shape_pt_sequence::int)<0""",
    )
    unused_points = db.execute("""SELECT feed,shape_id FROM shapes ANTI JOIN trips
        USING(feed,shape_id) GROUP BY ALL HAVING count(*)<2 ORDER BY ALL""").fetchall()
    reject(
        "stop event",
        """SELECT feed,trip_id FROM stop_times WHERE trip_id IS NULL
        OR stop_id IS NULL OR stop_sequence IS NULL OR stop_sequence::int<0 OR
        NOT coalesce(regexp_full_match(arrival_time,'[0-9]{2}:[0-5][0-9]:[0-5][0-9]'),false) OR
        NOT coalesce(regexp_full_match(departure_time,'[0-9]{2}:[0-5][0-9]:[0-5][0-9]'),false) OR
        coalesce(pickup_type,'0') NOT IN ('0','1','2','3') OR
        coalesce(drop_off_type,'0') NOT IN ('0','1','2','3') OR arrival_time>departure_time""",
    )
    # Keep the largest window bounded to one feed. The validated two-digit hours
    # allow chronological ordering without truncating at 24:00:00.
    for feed in FEEDS:
        reject(
            f"{feed} event order",
            """SELECT * FROM (
            SELECT trip_id,stop_sequence::int AS seq,arrival_time,lag(departure_time) OVER w prev,
                   lag(stop_sequence::int) OVER w prev_seq,lead(stop_id) OVER w following_stop
            FROM stop_times WHERE feed=?
            WINDOW w AS (PARTITION BY trip_id ORDER BY stop_sequence::int)
        ) WHERE prev>arrival_time OR seq=prev_seq OR (prev IS NULL AND following_stop IS NULL)""",
            (feed,),
        )
    dates = coverage(db)
    counts: dict[str, dict] = {feed: {} for feed in FEEDS}
    for table in (
        "agency",
        "stops",
        "trips",
        "stop_times",
        "calendar",
        "calendar_dates",
        "frequencies",
        "transfers",
        "shapes",
        "routes",
    ):
        for feed, n in db.execute(f"SELECT feed,count(*) FROM {table} GROUP BY feed").fetchall():
            counts[feed][table if table != "routes" else "route_records"] = n
    for feed, routes, missing in db.execute("""SELECT feed,count(DISTINCT route_id),
        count(*)-count(shape_id) FROM trips GROUP BY feed""").fetchall():
        counts[feed].update(routes=routes, without_shapes=missing)
    for feed, values in counts.items():
        require(
            all(
                values.get(k)
                for k in ("agency", "stops", "routes", "trips", "stop_times", "shapes")
            )
            and bool(dates.get(feed)),
            f"{feed} incomplete",
        )
    references = {k: db.execute(f"SELECT count(*) FROM {k}").fetchone()[0] for k in REFS}
    require(all(0 < n < 50000 for n in references.values()), "truncated station references")
    extra = db.execute("""SELECT count(*) FILTER(WHERE arrival_time>='24:00:00'),max(arrival_time)
        FROM stop_times""").fetchone()
    return dict(
        counts=counts,
        references=references,
        daily_trips=dates,
        unused_single_point_shapes=[list(row) for row in unused_points],
        overnight_events=extra[0],
        latest_arrival=extra[1],
        versions={
            k: [v, start, end]
            for k, v, start, end in db.execute(
                "SELECT feed,feed_version,feed_start_date,feed_end_date FROM feed_info"
            ).fetchall()
        },
    )


def audit(root: Path) -> dict:
    with closing(duckdb.connect(str(root / "gtfs.duckdb"), read_only=True)) as db:
        db.execute("SET threads=3; SET memory_limit='1700MB'")
        return validate(db)
