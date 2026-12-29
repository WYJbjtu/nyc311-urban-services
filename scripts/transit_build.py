"""Offline, edition-local build of a round-scan index. No service selection at build time."""

import json
import os
import sqlite3
import subprocess
import time
from collections import defaultdict
from contextlib import closing
from datetime import datetime
from pathlib import Path

import duckdb
import numpy as np

from backend.app.schemas.transit import Travel
from backend.app.services import transit_dates
from backend.app.services.transit_geo import anchors, resolve
from backend.app.services.transit_router import Network
from backend.app.services.transit_walk import Walk

MODES = ("bus", "subway", "sir", "lirr", "mnr", "ferry")
SCAN = Path(__file__).resolve().parents[1] / "backend/app/services/transit_scan.cpp"


def mode(feed: str, route: str, route_type: str) -> str:
    if route_type == "3":  # Includes the Rockaway shuttle buses in NYC Ferry GTFS.
        return "bus"
    if feed in {"subway", "supplement"}:
        return "sir" if route in {"SI", "SIR"} else "subway"
    if feed in {"siferry", "ferry"}:
        return "ferry"
    return feed if feed in MODES else "bus"


def public(feed: str, key: str) -> str:
    return f"{'subway' if feed == 'supplement' else feed}:{key}"


def seconds(value: str) -> int:
    h, m, s = map(int, value.split(":"))
    return h * 3600 + m * 60 + s


def instances(start: str, end: str, headway: str, exact: str | None) -> range:
    # Never convert an approximate headway to a fictitious exact departure.
    if exact != "1" or int(headway) < 1 or seconds(start) >= seconds(end):
        raise ValueError("Unscheduled/invalid headways require a frequency model; not activating")
    return range(seconds(start), seconds(end), int(headway))


def timetable(root: Path, db: duckdb.DuckDBPyConnection, info: sqlite3.Connection) -> dict:
    folder = root / "routing"
    db.execute("SET threads=3; SET memory_limit='1600MB'")
    rows = db.execute("""SELECT feed,stop_id,stop_name,stop_lon::DOUBLE,stop_lat::DOUBLE
        FROM stops WHERE parent_station IS NULL ORDER BY feed,stop_id""").fetchall()
    points = {public(f, k): (name, x, y) for f, k, name, x, y in rows}
    ids = {key: i for i, key in enumerate(points)}
    db.execute("CREATE TEMP TABLE nodes(key VARCHAR PRIMARY KEY, idx INTEGER)")
    db.executemany("INSERT INTO nodes VALUES (?,?)", list(ids.items()))
    db.execute("""CREATE TEMP TABLE platforms AS SELECT feed,stop_id,idx FROM stops
        JOIN nodes ON key=(CASE WHEN feed='supplement' THEN 'subway' ELSE feed END)
        ||':'||coalesce(parent_station,stop_id)""")
    db.execute("""CREATE TEMP TABLE runs AS SELECT feed,trip_id,route_id,service_id,
        coalesce(route_short_name, route_long_name,route_id) as label,
        coalesce(trip_headsign,'') as headsign,shape_id,route_type,
        (row_number() OVER (ORDER BY feed,trip_id)-1)::INTEGER as run
        FROM trips JOIN routes USING(feed,route_id)""")
    db.execute("""CREATE TEMP MACRO secs(t) AS (
         split_part(t,':',1)::INT * 3600 + split_part(t,':',2)::INT * 60
         + split_part(t,':',3)::INT)""")
    frequencies = defaultdict(list)
    for feed, trip, start, end, step, exact in db.execute("SELECT * FROM frequencies").fetchall():
        frequencies[feed, trip].extend(instances(start, end, step, exact))
    info.execute("""CREATE TABLE rides(id INTEGER PRIMARY KEY,feed TEXT,trip TEXT,
                  route TEXT,headsign TEXT,shape TEXT,service TEXT)""")
    services: dict[tuple, int] = {}
    routes: dict[tuple, int] = {}
    times = trip_count = 0
    with (folder / "calls").open("wb") as calls, (folder / "trips").open("wb") as trips:
        for (feed,) in db.execute("SELECT DISTINCT feed FROM runs ORDER BY feed").fetchall():
            data = db.execute(
                """SELECT run,idx,secs(arrival_time) ar,secs(departure_time) dp,
                    (coalesce(pickup_type,'0')='0')::INT +
                    2*(coalesce(drop_off_type,'0')='0')::INT flags,stop_sequence::INT seq
                FROM stop_times JOIN runs USING(feed,trip_id)
                JOIN platforms USING(feed,stop_id) WHERE feed=? ORDER BY run,seq""",
                [feed],
            ).fetchnumpy()
            events = np.stack([data[key] for key in ("idx", "ar", "dp", "flags", "seq")], axis=1)
            splits = np.flatnonzero(np.diff(data["run"])) + 1
            backwards = events[1:, 1] < events[:-1, 2]
            backwards[splits - 1] = False
            if (
                backwards.any()
                or (events[:, 1] > events[:, 2]).any()
                or events[:, 1].min() < 0
                or events[:, 2].max() >= 47 * 3600
            ):
                raise ValueError(f"Invalid trip chronology in {feed}")
            events.astype("<i4", copy=False).tofile(calls)
            bounds = np.r_[0, splits, len(events)]
            records, metadata = [], []
            rows = db.execute("SELECT * FROM runs WHERE feed=? ORDER BY run", [feed]).fetchall()
            if len(rows) != len(bounds) - 1 or np.diff(bounds).min() < 2:
                raise ValueError("Missing stop times")
            for k, (_, trip, route, service, label, headsign, shape, kind, run) in enumerate(rows):
                first, last = bounds[k : k + 2]
                if data["run"][first] != run:
                    raise ValueError("Trip index mismatch")
                svc = services.setdefault((feed, service), len(services))
                line = routes.setdefault((feed, route), len(routes))
                vehicle = 1 << MODES.index(mode(feed, route, kind))
                dep = int(events[first, 2])
                for at in frequencies.get((feed, trip), [dep]):
                    records.append((svc, vehicle, first + times, last + times, line, at - dep))
                    metadata.append((trip_count, feed, trip, label, headsign, shape, service))
                    trip_count += 1
            np.asarray(records, dtype="<i4").tofile(trips)
            info.executemany("INSERT INTO rides VALUES (?,?,?,?,?,?,?)", metadata)
            times += len(events)
    if times != db.execute("SELECT count(*) FROM stop_times").fetchone()[0]:
        raise ValueError("Unmapped calls")
    info.execute("CREATE INDEX by_trip ON rides(feed,trip)")
    info.execute("CREATE TABLE shapes(feed,shape,points BLOB,PRIMARY KEY(feed,shape))")
    groups = db.execute("""SELECT feed,shape_id,
        list([shape_pt_lon::DOUBLE, shape_pt_lat::DOUBLE] ORDER BY shape_pt_sequence::INT)
        FROM shapes GROUP BY feed,shape_id""")
    while batch := groups.fetchmany(64):
        info.executemany(
            "INSERT INTO shapes VALUES(?,?,?)",
            ((feed, shape, np.asarray(pts, dtype="<f8").tobytes()) for feed, shape, pts in batch),
        )
    info.commit()
    shuttle = [
        public(f, k)
        for f, k in db.execute("""
        SELECT DISTINCT feed,stop_id FROM stop_times JOIN trips USING(feed,trip_id)
        JOIN routes USING(feed,route_id) WHERE feed='ferry' AND route_type='3'
    """).fetchall()
    ]
    meta = {"stops": points, "services": list(services), "modes": MODES, "shuttle": shuttle}
    (folder / "meta.json").write_text(json.dumps(meta, separators=(",", ":")))
    return {
        "physical_nodes": len(ids),
        "indexed_trips": trip_count,
        "calls": times,
        "services": len(services),
        "frequency_templates": len(frequencies),
    }


def connections(root: Path, db: duckdb.DuckDBPyConnection, info: sqlite3.Connection) -> dict:
    folder = root / "routing"
    meta = json.loads((folder / "meta.json").read_bytes())
    stops = meta["stops"]
    shuttle = set(meta["shuttle"])

    def margin(key: str) -> int:
        return 0 if key in shuttle else Network.allowance(key)

    ids = {key: i for i, key in enumerate(stops)}
    links = {(i, i): (0, max(60, 2 * margin(key))) for key, i in ids.items()}
    for a, b, walk in Walk(root).transfers():
        links[ids[a], ids[b]] = (walk, walk + max(45, margin(a) + margin(b)))
    explicit = {}
    timed = []
    for (
        feed,
        a,
        b,
        kind,
        minimum,
        t1,
        t2,
        r1,
        r2,
    ) in db.execute("""SELECT feed,from_stop_id,to_stop_id,
        transfer_type,min_transfer_time,from_trip_id,to_trip_id,from_route_id,to_route_id
        FROM transfers""").fetchall():
        pair = (ids[public(feed, a)], ids[public(feed, b)])
        if t1 or t2 or r1 or r2:
            if kind != "1" or not t1 or not t2 or r1 or r2 or a != b:
                raise ValueError("Unsupported specific transfer: refusing to weaken a constraint")
            src, dst = [
                info.execute(
                    "SELECT id FROM rides WHERE feed=? AND trip=?", (feed, trip)
                ).fetchone()[0]
                for trip in (t1, t2)
            ]
            timed.append((pair[0], src, dst))
            continue
        if kind not in {"0", "1", "2", "3"}:
            raise ValueError("Unsupported transfer type")
        rule = -1 if kind == "3" else int(minimum or 0)
        if pair in explicit and explicit[pair] != rule:
            raise ValueError("Conflicting transfer rules across timetable editions")
        explicit[pair] = rule
    for pair, minimum in explicit.items():
        if minimum == -1:
            links.pop(pair, None)
        else:
            # Internal station passages are official connections, not OSM sidewalks.
            # Do not claim that a zero minimum means a zero-duration platform change.
            same = pair[0] == pair[1]
            seconds_needed = max(minimum, 30 if same else 90)
            links[pair] = (0 if same else seconds_needed, seconds_needed)
    np.asarray([(*k, *v) for k, v in sorted(links.items())], dtype="<i4").tofile(folder / "links")
    np.asarray(timed, dtype="<i4").tofile(folder / "timed")
    internal = [pair for pair, sec in explicit.items() if sec >= 0 and pair[0] != pair[1]]
    (folder / "internal.json").write_text(json.dumps(internal))
    return {
        "transfer_links": len(links),
        "timed_transfers": len(timed),
        "published_links": len(explicit),
    }


def compile_engine(root: Path) -> None:
    subprocess.run(
        [
            "g++",
            "-std=c++20",
            "-O3",
            "-Wall",
            "-Wextra",
            "-Werror",
            str(SCAN),
            "-o",
            str(root / "route-scan"),
        ],
        env={"PATH": os.defpath, "TMPDIR": str(root)},
        check=True,
        timeout=120,
    )


def preflight(root: Path) -> dict:
    """Exercise the staged executable, walking links and timetable before publication."""
    receipt = json.loads((root / "raw/subway.zip.json").read_bytes())
    day = datetime.fromisoformat(receipt["acquired"]).astimezone(transit_dates.NY).date()
    epoch = transit_dates.departure(day, "08:00")
    net = Network(root)
    a, b = resolve(root, "subway:101"), resolve(root, "subway:127")
    query = Travel(destination=b["id"])
    start = time.perf_counter()
    candidates = net.scan(query, day, epoch, [a], b, 1, False)[0, 0]
    if not candidates or not net.itinerary(candidates[0], epoch, a, b, query.walk_m)["ride_min"]:
        raise ValueError("Staged network failed end-to-end rail check")
    route_ms = (time.perf_counter() - start) * 1000
    origins = anchors(root)
    start = time.perf_counter()
    batch = net.scan(query, day, epoch, origins, b, 3, True)
    batch_ms = (time.perf_counter() - start) * 1000
    complete = sum(all(batch[i, s] for s in range(3)) for i in range(len(origins)))
    if complete < len(origins) / 2 or not origins:
        raise ValueError("Staged network failed many-to-one coverage check")
    return {
        "route_ms": round(route_ms, 1),
        "batch_ms": round(batch_ms, 1),
        "batch_origins": len(origins),
        "batch_complete": complete,
        "benchmark_date": day.isoformat(),
    }


def build(root: Path) -> dict:
    from scripts import transit_geo, transit_walk

    start = time.perf_counter()
    stats = transit_geo.build(root)
    folder = root / "routing"
    folder.mkdir(exist_ok=True)
    compile_engine(root)
    rides = folder / "detail.sqlite"
    rides.unlink(missing_ok=True)
    with (
        closing(duckdb.connect(str(root / "gtfs.duckdb"), read_only=True)) as db,
        closing(sqlite3.connect(rides)) as info,
    ):
        stats.update(timetable(root, db, info))
        meta = json.loads((folder / "meta.json").read_bytes())
        points = {k: (lon, lat) for k, (_, lon, lat) in meta["stops"].items()}
        stats.update(transit_walk.build(root, points))
        stats.update(connections(root, db, info))
    stats.update(preflight(root))
    return {
        **stats,
        "algorithm": "Reverse trip profiles · round scan",
        "build_seconds": round(time.perf_counter() - start, 3),
    }
