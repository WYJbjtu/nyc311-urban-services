"""Build the atlas read model in a staged GTFS edition; no trip geometry is clipped here."""

import json
import sqlite3
from collections import defaultdict
from contextlib import closing
from pathlib import Path

import duckdb
from shapely import LineString, Point, STRtree

from backend.app.ai.geosearch import boundaries
from backend.app.ai.rent_geo import _layer
from backend.app.schemas.geography import BOROUGHS, DISTRICTS


def _mode(feed: str, route_id: str) -> str:
    if feed in {"subway", "supplement"}:
        return "sir" if route_id == "SI" else "subway"
    if feed in {"ferry", "siferry"}:
        return "ferry"
    return feed if feed in {"lirr", "mnr", "sir"} else "bus"


def _access(ada: str | None, notes: str | None, boarding: str | None) -> str:
    if ada:
        label = {"0": "Not ADA accessible", "1": "ADA accessible", "2": "Partial ADA access"}
        return label[ada] + (f" · {notes}" if notes and notes != "NaN" else "")
    return {"1": "Wheelchair boarding reported", "2": "Wheelchair boarding unavailable"}.get(
        boarding, "Not reported"
    )


def _locations(src: duckdb.DuckDBPyConnection, out: sqlite3.Connection) -> dict:
    layer, ntas = boundaries(), _layer("nta")
    if not layer or not ntas:
        raise ValueError("Transit requires the verified DCP district and NTA reference indexes")
    codes, areas = list(layer.districts), list(ntas.polygons)
    districts = STRtree(list(layer.districts.values()))
    neighborhoods = STRtree(list(ntas.polygons.values()))
    centers = {name: polygon.representative_point() for name, polygon in ntas.polygons.items()}
    # Never anchor at an operational timing point (e.g. a rail yard). Prefer
    # regular weekdays to weekend-only stops; calendars still govern each trip.
    weekdays = set(
        src.execute("""
        SELECT feed,service_id FROM calendar
        WHERE '1' IN (monday,tuesday,wednesday,thursday,friday)
        UNION SELECT feed,service_id FROM calendar_dates
        WHERE exception_type='1' AND isodow(strptime(date,'%Y%m%d'))<=5
        AND feed NOT IN (SELECT feed FROM calendar)
    """).fetchall()
    )
    boardable = {}
    for uid, feed, service in out.execute("SELECT raw,feed,service FROM calls WHERE headsign<>''"):
        boardable[uid] = boardable.get(uid, False) or (feed, service) in weekdays
    choices: dict[str, list[tuple[bool, bool, float, str]]] = defaultdict(list)
    stops: dict[str, dict] = {}
    aliases: dict[str, str] = {}
    bus: dict[str, list[tuple[str, Point]]] = defaultdict(list)
    # NYC Ferry also publishes Rockaway shuttle buses in the ferry namespace.
    shuttle_stops = {
        row[0]
        for row in src.execute("""
        SELECT DISTINCT stop_id FROM trips JOIN routes USING(feed,route_id)
        JOIN stop_times USING(feed,trip_id) WHERE feed='ferry' AND route_type='3'
    """).fetchall()
    }
    rows = src.execute("""
        SELECT p.feed, p.stop_id, p.stop_name, stop_lon::DOUBLE, stop_lat::DOUBLE,
               wheelchair_boarding, s.ada, s.ada_notes, coalesce(c.complex_name,g.name), s.division
        FROM stops p
        LEFT JOIN stations s ON p.feed IN ('subway', 'supplement') AND p.stop_id=s.gtfs_stop_id
        LEFT JOIN complexes c ON s.complex_id=c.complex_id
        LEFT JOIN (SELECT complex_id,min(stop_name) AS name FROM stations
                   GROUP BY complex_id HAVING count(*)>1) g ON g.complex_id=s.complex_id
        WHERE coalesce(p.parent_station, '')='' AND coalesce(p.location_type, '0') IN ('0','1')
        ORDER BY p.feed='supplement', p.feed='mtabs', p.feed, stop_id
    """)
    for row in rows.fetchall():
        feed, sid, name, lon, lat, wheelchair, ada, notes, complex_name, division = row
        raw = f"{feed}:{sid}"
        uid = f"subway:{sid}" if feed == "supplement" else raw
        mode = _mode(feed, "SI" if division == "SIR" else "")
        point = Point(layer.projection.transform(lon, lat))
        # The same MTA pole can appear in borough and Bus Co files, sometimes with
        # slightly different surveyed points. Keep every raw ID for actual routing.
        if mode == "bus":
            for other, location in bus[sid]:
                if point.distance(location) * 1200 / 3937 <= 30:
                    uid = other
                    break
            else:
                bus[sid].append((uid, point))
        elif feed == "ferry" and sid in shuttle_stops:
            mode = "bus"
        aliases[raw] = uid
        if uid in stops:
            continue
        place = {
            "id": uid,
            "name": name,
            "lon": lon,
            "lat": lat,
            "mode": mode,
            "accessible": _access(ada, notes, wheelchair),
        }
        if complex_name:
            place["complex"] = complex_name
        cds = [codes[i] for i in districts.query(point, predicate="within")]
        if len(cds) == 1:
            place["borough"] = BOROUGHS[cds[0] // 100 - 1]
            if cds[0] in DISTRICTS:
                place["district"] = cds[0]
                for idx in neighborhoods.query(point, predicate="within"):
                    area = areas[idx]
                    if uid in boardable and place["borough"] in ntas.data["borough"][area]:
                        # Sampling is deliberately station-oriented, not a claim
                        # about an apartment, an NTA centroid or all its residents.
                        choices[area].append(
                            (not boardable[uid], mode == "bus", point.distance(centers[area]), uid)
                        )
        stops[uid] = place
    out.executemany("INSERT INTO aliases VALUES (?, ?)", aliases.items())
    out.executemany(
        "INSERT INTO stops VALUES (?, ?)", ((k, json.dumps(v)) for k, v in stops.items())
    )
    out.executemany(
        "INSERT INTO anchors VALUES (?, ?)", ((k, min(v)[-1]) for k, v in sorted(choices.items()))
    )
    entrances = src.execute("""
        SELECT DISTINCT gtfs_stop_id, entrance_longitude::DOUBLE,
               entrance_latitude::DOUBLE, stop_name || ' · ' || entrance_type
        FROM entrances WHERE entry_allowed='YES'
    """).fetchall()
    # A shared stair may list two constituent stations, e.g. A12; D13 at 145 St.
    out.executemany(
        "INSERT INTO entrances VALUES (?, ?, ?, ?)",
        (
            ("subway:" + ref.strip(), lon, lat, name)
            for ids, lon, lat, name in entrances
            for ref in ids.split(";")
        ),
    )
    return {
        "atlas_stops": len(stops),
        "atlas_entrances": len(entrances),
        "residential_ntas": len(areas),
        "sampled_ntas": len(choices),
    }


def _timetable(src: duckdb.DuckDBPyConnection, out: sqlite3.Connection) -> None:
    routes = src.execute("""
        SELECT feed, route_id, coalesce(route_short_name, route_long_name, route_id),
               coalesce(route_long_name, route_short_name, route_id), route_type
        FROM routes
    """).fetchall()
    out.executemany(
        "INSERT INTO routes VALUES (?, ?, ?, ?, ?)",
        (
            (f, r, label, name, "bus" if kind == "3" else _mode(f, r))
            for f, r, label, name, kind in routes
        ),
    )
    links = src.execute("""
        SELECT DISTINCT feed, from_stop_id, to_stop_id, min_transfer_time::INTEGER
        FROM transfers WHERE feed IN ('subway','supplement') AND from_stop_id<>to_stop_id
        AND transfer_type IN ('0','1','2') AND from_trip_id IS NULL AND to_trip_id IS NULL
    """).fetchall()
    out.executemany("INSERT INTO links VALUES (?,?,?,?)", links)
    # Collapse runs to service-day calls. Preserve the published boarding flag;
    # an alight-only terminal must not advertise departure destinations.
    calls = src.execute("""
        WITH ends AS (
            SELECT feed,trip_id,max(stop_sequence::INTEGER) AS seq,
                   arg_max(stop_name,stop_sequence::INTEGER) AS destination
            FROM stop_times JOIN stops USING(feed,stop_id) GROUP BY feed,trip_id
        )
        SELECT DISTINCT t.feed, t.service_id, t.route_id,
               t.feed || ':' || coalesce(p.parent_station,p.stop_id),
               CASE WHEN coalesce(x.pickup_type,'0')='0' AND x.stop_sequence::INTEGER<e.seq
                    THEN coalesce(x.stop_headsign,t.trip_headsign,e.destination,'') ELSE '' END
        FROM stop_times x JOIN trips t USING (feed,trip_id) JOIN stops p USING(feed,stop_id)
        JOIN ends e USING(feed,trip_id)
        WHERE coalesce(x.pickup_type,'0')='0' OR coalesce(x.drop_off_type,'0')='0'
    """)
    while batch := calls.fetchmany(20_000):
        out.executemany("INSERT INTO calls VALUES (?, ?, ?, ?, ?)", batch)
    out.execute("CREATE INDEX schedule ON calls(feed,service)")
    patterns = src.execute("""
        SELECT DISTINCT feed, service_id, route_id, shape_id FROM trips WHERE shape_id IS NOT NULL
    """).fetchall()
    out.executemany("INSERT INTO patterns VALUES (?, ?, ?, ?)", patterns)
    paths = src.execute("""
        SELECT feed, shape_id, list([shape_pt_lon::DOUBLE,shape_pt_lat::DOUBLE]
                                    ORDER BY shape_pt_sequence::INTEGER)
        FROM shapes GROUP BY feed,shape_id
    """)
    while batch := paths.fetchmany(32):
        for feed, shape, points in batch:
            if len(points) < 2:
                continue
            path = LineString(points)
            out.execute(
                "INSERT INTO paths VALUES (?,?,?,?,?,?,?,?,?)",
                (
                    feed,
                    shape,
                    *path.bounds,
                    path.simplify(0.0012, preserve_topology=False).wkb,
                    path.simplify(0.00025, preserve_topology=False).wkb,
                    path.wkb,
                ),
            )


def build(root: Path) -> dict:
    """Use the immutable research references; do not write the analytical stores."""
    path = root / "geo.sqlite"
    path.unlink(missing_ok=True)
    with (
        closing(duckdb.connect(str(root / "gtfs.duckdb"), read_only=True)) as src,
        closing(sqlite3.connect(path)) as out,
    ):
        src.execute("SET threads=2; SET memory_limit='1200MB'")
        out.executescript("""
            CREATE TABLE stops(id TEXT PRIMARY KEY, place TEXT);
            CREATE TABLE aliases(raw TEXT PRIMARY KEY, id TEXT REFERENCES stops);
            CREATE TABLE anchors(area TEXT PRIMARY KEY, id TEXT REFERENCES stops);
            CREATE TABLE entrances(id TEXT REFERENCES stops, lon REAL, lat REAL, name TEXT);
            CREATE TABLE routes(feed, route_id, label, name, mode, PRIMARY KEY(feed, route_id));
            CREATE TABLE calls(feed, service, route_id, raw, headsign);
            CREATE TABLE links(feed, src, dst, min_transfer);
            CREATE TABLE patterns(feed, service, route_id, shape);
            CREATE TABLE paths(feed, shape, west, south, east, north, city, borough, street,
                               PRIMARY KEY(feed, shape));
        """)
        _timetable(src, out)
        counts = _locations(src, out)
        if (
            out.execute("PRAGMA foreign_key_check").fetchone()
            or out.execute(
                "SELECT 1 FROM calls LEFT JOIN aliases USING(raw) WHERE id IS NULL LIMIT 1"
            ).fetchone()
        ):
            raise ValueError("Unmapped atlas stop reference")
        out.commit()
    return counts
