"""Public reference and edition-scoped atlas reads. Distances here are never walking paths."""

import hashlib
import json
import math
import re
import sqlite3
from collections import OrderedDict, defaultdict
from contextlib import closing
from dataclasses import dataclass
from datetime import date as Day
from functools import cache, lru_cache
from pathlib import Path
from threading import Lock

import duckdb
from shapely import box, clip_by_rect, from_wkb, get_parts

from backend.app.ai import discovery, places
from backend.app.ai.geography import PublicArea
from backend.app.db.edition import sha256, stamp
from backend.app.schemas.geography import BOROUGHS
from backend.app.services.transit_dates import services


@lru_cache(maxsize=2)
def _verify(root: Path, identity: tuple[int, int, int], filename: str = "geo.sqlite") -> None:
    from backend.app.services.transit_store import artifact_digest

    path = root / filename
    if sha256(path) != artifact_digest(root, path.name) or stamp(path) != identity:
        raise OSError("Unverified transit catalogue")


def _open(root: Path) -> sqlite3.Connection:
    path = root / "geo.sqlite"
    # Before publication the staged read model is checked by the builder.
    if (root / "manifest.json").exists():
        _verify(root, stamp(path))
    return sqlite3.connect(path.absolute().as_uri() + "?mode=ro&immutable=1", uri=True)


def _schedule(root: Path) -> duckdb.DuckDBPyConnection:
    path = root / "gtfs.duckdb"
    if (root / "manifest.json").exists():
        _verify(root, stamp(path), path.name)
    try:
        return duckdb.connect(str(path), read_only=True)
    except duckdb.Error as exc:
        raise OSError("Schedule unavailable") from exc


@lru_cache(maxsize=2)
def _complexes(root: Path) -> dict[str, str]:
    # The geo index's optional 'complex' is a display name, not an ID. Include
    # single-stop complexes and never match a ridership observation by name.
    with closing(_schedule(root)) as db:
        return {
            "subway:" + station: str(code)
            for station, code in db.execute(
                "SELECT gtfs_stop_id, complex_id FROM stations WHERE complex_id IS NOT NULL"
            ).fetchall()
        }


# A ferry's GTFS coordinate is often out on the water. These are the published
# shore-side landing boroughs (NYC Ferry route pages and DOT Staten Island
# Ferry terminals), verified against this feed's ID *and* name. They do not
# supply a statistical district, a land position or a routing adjustment.
_LANDINGS = {
    "ferry:17": ("East 34th Street", "MANHATTAN"),
    "ferry:113": ("East 90th St", "MANHATTAN"),
    "ferry:138": ("Midtown West 39th St-Pier 79", "MANHATTAN"),
    "ferry:136": ("Battery Park City/Vesey St.", "MANHATTAN"),
    "ferry:25": ("Roosevelt Island", "MANHATTAN"),
    "ferry:115": ("Corlears Hook", "MANHATTAN"),
    "ferry:114": ("Stuyvesant Cove", "MANHATTAN"),
    "ferry:112": ("Soundview", "BRONX"),
    "ferry:141": ("Ferry Point Park", "BRONX"),
    "ferry:137": ("St. George", "STATEN ISLAND"),
    "siferry:stgeorge": ("St. George Ferry Terminal", "STATEN ISLAND"),
    "ferry:88": ("Rockaway", "QUEENS"),
    "ferry:20": ("Dumbo/Fulton Ferry", "BROOKLYN"),
    "ferry:23": ("Bay Ridge", "BROOKLYN"),
    "ferry:120": ("Brooklyn Navy Yard", "BROOKLYN"),
    "ferry:11": ("Atlantic Ave/BBP Pier 6", "BROOKLYN"),
    "ferry:24": ("Red Hook/Atlantic Basin", "BROOKLYN"),
    "ferry:8": ("South Williamsburg", "BROOKLYN"),
    "ferry:18": ("Greenpoint", "BROOKLYN"),
    "ferry:118": ("Sunset Park/BAT", "BROOKLYN"),
}


def _display(place: dict) -> dict:
    landing = _LANDINGS.get(place["id"])
    if not landing or place["name"] != landing[0] or place.get("borough") == landing[1]:
        return place
    result = dict(place, borough=landing[1])
    result.pop("district", None)
    return result


def _key(name: str) -> str:
    text = places._normalize(name)
    return re.sub(
        r"\b(?:boulevard|road|parkway|center)\b",
        lambda m: {"boulevard": "blvd", "road": "rd", "parkway": "pkwy", "center": "ctr"}[m[0]],
        text,
    )


@dataclass
class Catalog:
    stops: dict[str, dict]
    aliases: dict[str, str]
    names: dict[str, set[str]]
    samples: list[dict]
    entrances: list[tuple]
    links: dict[tuple[str, str], list[tuple[str, int | None]]]


@lru_cache(maxsize=2)
def _catalog(root: Path) -> Catalog:
    with closing(_open(root)) as db:
        # A published timing point can prohibit both pickup and drop-off on
        # every trip. Do not make it resolvable even via a guessed raw ID.
        aliases = dict(db.execute("SELECT * FROM aliases"))
        public = {aliases[raw] for (raw,) in db.execute("SELECT DISTINCT raw FROM calls")}
        stops = {
            uid: json.loads(p)
            for uid, p in db.execute("SELECT id,place FROM stops")
            if uid in public
        }
        names = defaultdict(set)
        for uid, p in stops.items():
            names[_key(p["name"])].add(uid)
            if p.get("complex"):
                names[_key(p["complex"])].add(uid)
        samples = [
            {**stops[uid], "area": area, "routes": []}
            for area, uid in db.execute("SELECT area,id FROM anchors ORDER BY area")
            if uid in public
        ]
        links = defaultdict(list)
        for feed, a, b, seconds in db.execute("SELECT * FROM links"):
            links[feed, "subway:" + a].append(("subway:" + b, seconds))
        return Catalog(
            stops,
            {raw: uid for raw, uid in aliases.items() if uid in public},
            names,
            samples,
            db.execute("SELECT * FROM entrances").fetchall(),
            links,
        )


def anchors(root: Path) -> list[dict]:
    """One actual station or bus stop per sampled DCP residential NTA, not its centroid."""
    return [dict(p) for p in _catalog(root).samples]


# Explicit transit-only references for landmarks whose original OTI point is
# inside restricted grounds. Never connect across a wall or move the analytical
# district/rental context. OSM nodes 1506445762, 4676427530 and 3913316397
# (© OpenStreetMap contributors); River Ave junction: NYC OTI CSCL 25D.
_REFERENCES = {
    ("Columbia University", "MANHATTAN"): (
        -73.9638012,
        40.807987,
        "Broadway / W 116 St · outside gate",
    ),
    ("Morningside Heights", "MANHATTAN"): (-73.9638012, 40.807987, "Broadway / W 116 St"),
    ("Grand Central Terminal", "MANHATTAN"): (-73.9770781, 40.7520653, "main MNR entrance"),
    ("Bronx Zoo", "BRONX"): (-73.8818534, 40.851587, "Southern Boulevard gate"),
    ("Yankee Stadium", "BRONX"): (-73.925929136085, 40.827819819352, "River Ave / E 161 St"),
}


def _public(p: PublicArea | places.Landmark) -> dict:
    lon, lat = p.anchor if isinstance(p, PublicArea) else (p.lon, p.lat)
    name = p.name
    if gate := _REFERENCES.get((name, p.borough)):
        lon, lat, label = gate
        name += " · " + label
    uid = hashlib.sha256(f"{p.name}|{lon:.6f}|{lat:.6f}".encode()).hexdigest()[:20]
    item = dict(
        id="place:" + uid, name=name, lon=lon, lat=lat, mode="place", borough=p.borough, routes=[]
    )
    if p.district:
        item["district"] = p.district
    if not gate and isinstance(p, PublicArea) and p.kind in ("neighborhood", "area"):
        item["name"] += " · public reference point"
    return item


@cache
def _public_index() -> tuple[dict[str, dict], dict[str, set[str]]]:
    """Use the verified local catalogue, not arbitrary coordinates or an online autocomplete."""
    points: dict[str, dict] = {}
    by_name = defaultdict(set)
    for index in (places._index()[1], *discovery._index()):
        for name, group in index.items():
            key = _key(name)
            if by_name.get(key):
                continue
            seen = set()
            for p in group:
                # The older MTA landmarks are superseded by the timetable, except
                # for purpose-built aliases and named complexes outside GTFS.
                if isinstance(p, places.Landmark) and p.name.casefold().endswith(" station"):
                    if key == _key(p.name) and "/" not in p.name:
                        continue
                identity = (p.name.casefold(), p.borough, p.district)
                if identity in seen:
                    continue
                seen.add(identity)
                place = _public(p)
                points[place["id"]] = place
                by_name[key].add(place["id"])
    # A campus and neighbourhood can name the very same verified transit
    # entrance. Accept their combined name only for an identical local gate.
    for (site, borough), gate in _REFERENCES.items():
        if not re.search("University|College|Institute", site):
            continue
        for (area, parent), alternate in _REFERENCES.items():
            if area == site or parent != borough or gate[:2] != alternate[:2]:
                continue
            ids = by_name.get(_key(site), set())
            if len(ids) == 1 and points[next(iter(ids))]["borough"] == borough:
                for suffix in ("", " campus"):
                    by_name.setdefault(_key(f"{site} {area}{suffix}"), ids.copy())
    return points, by_name


# Intersection and GeoSearch handles exist only for locally verified public
# references. No API accepts a client- or model-supplied coordinate pair.
_registered: OrderedDict[str, dict] = OrderedDict()
_lock = Lock()


def register(area: PublicArea) -> dict:
    if area.kind not in {"point", "intersection", "neighborhood", "area"}:
        raise ValueError("Choose a public point, not an entire road")
    point = _public(area)
    with _lock:
        _registered[point["id"]] = point
        if len(_registered) > 1024:
            _registered.popitem(last=False)
    return dict(point)


def _terms(q: str) -> tuple[str, str, str, str]:
    text, sep, suffix = q.rpartition(",")
    borough = suffix.strip().upper() if sep and suffix.strip().upper() in BOROUGHS else ""
    text = (text if borough else q).strip()
    # Preserve explicit source qualifiers before ordinary landmark normalization
    # would collapse 'subway station' to 'station'. Never infer one by distance.
    qualifier = r"(subway|lirr|mnr|metro[- ]north|sir|bus stop)"
    hint = re.match(qualifier + r"\s+", text, re.I) or re.search(
        r"\s+" + qualifier + r"(?: station)?$", text, re.I
    )
    mode = ""
    if hint:
        text = text[: hint.start()] + text[hint.end() :]
        mode = hint[1].lower()
        if mode.startswith("metro"):
            mode = "mnr"
        elif mode == "bus stop":
            mode = "bus"
    key = _key(text)
    return key, key.removesuffix(" station"), borough, mode


def _public_hits(q: str, prefix: bool = False) -> list[dict]:
    key, _, borough, hint = _terms(q)
    if hint:
        return []
    points, names = _public_index()
    ids = names.get(key, set())
    if not ids and prefix and len(key) >= 3:
        ids = {uid for k, values in names.items() if k.startswith(key) for uid in values}
    result = [points[uid] for uid in ids if not borough or points[uid]["borough"] == borough]
    if not result and ("&" in q or " and " in key):
        from backend.app.ai.streets import search_streets

        result = [
            register(p)
            for p in search_streets(q.partition(",")[0], borough or None)
            if p.kind == "intersection"
        ]
    return sorted(result, key=lambda p: (len(p["name"]), p["name"], p["id"]))


class UnresolvedPlace(ValueError):
    """A missing or ambiguous public endpoint is not an outage or calendar error."""


class AmbiguousPlace(UnresolvedPlace):
    """Several verified endpoints remain; a trip needs a user selection."""


def stop_ids(root: Path, query: str) -> list[str]:
    """Exact stop identities. Accept reordered words only for an unambiguous street number.

    Timetables often invert the neighbourhood and numbered street. Require the full
    multiset of tokens, never a prefix, a subset, or a reordered intersection.
    """
    data = _catalog(root)
    key, short, borough, hint = _terms(query)
    matches = data.names.get(key) or data.names.get(short)
    if not matches and len(short.split()) >= 3 and len(re.findall(r"\d+", short)) == 1:
        words = sorted(short.split())
        matches = {
            uid
            for name, ids in data.names.items()
            if sorted(name.split()) == words
            for uid in ids
            if data.stops[uid]["mode"] in {"subway", "lirr", "sir", "mnr"}
        }
    return sorted(
        uid
        for uid in matches or ()
        if (not borough or data.stops[uid].get("borough") == borough)
        and (not hint or data.stops[uid]["mode"] == hint)
    )


def resolve(root: Path, query: str) -> dict:
    """Exact local resolution. Never auto-choose a fuzzy match or one of several campuses."""
    q = query.strip()
    if q.startswith("place:"):
        with _lock:
            registered = _registered.get(q)
        point = registered or _public_index()[0].get(q)
        if point:
            return dict(point)
        raise UnresolvedPlace("Public reference expired; choose the site again")
    data = _catalog(root)
    if q in data.aliases:
        return {**data.stops[data.aliases[q]], "routes": []}
    key, _, borough, _ = _terms(q)
    candidates = [data.stops[uid] for uid in stop_ids(root, q)]
    public = _public_hits(q)
    if len(candidates) == 1 and (not public or key.endswith(" station")):
        return {**candidates[0], "routes": []}
    if len(public) == 1:
        return dict(public[0])
    if candidates or public:
        raise AmbiguousPlace(
            "Several public matches. Select a stop, borough or campus from Search."
        )
    # A common English format omits the comma before the borough. Try that only
    # after testing the entire name, so e.g. a station named East New York wins.
    if not borough and "," not in q:
        for name in BOROUGHS:
            if q.upper().endswith(" " + name):
                return resolve(root, f"{q[: -len(name)].strip()}, {name}")
    raise UnresolvedPlace("No verified public match. Choose a place or stop from Search.")


type Route = tuple[str, str]


def _series(key: Route, item: dict) -> str:
    if item["mode"] == "subway":
        from backend.app.services.transit_identity import SUBWAY_LINES

        return SUBWAY_LINES.get(key[1], item["route"])
    if item["mode"] == "lirr":
        return item["route"].removesuffix(" Branch")
    return item["route"]


@dataclass
class Board:
    selected: tuple[Route, ...]
    routes: dict[Route, dict]
    stops: dict[str, set[Route]]
    directions: dict[str, set[str]]
    paths: dict[tuple[str, str], set[Route]]

    def labels(self, uid: str) -> list[str]:
        return sorted({self.routes[k]["route"] for k in self.stops.get(uid, ())})

    def match(self, mode: str, route: str) -> set[Route]:
        labels = {k for k, r in self.routes.items() if not mode or r["mode"] == mode}
        if not route:
            return labels
        text = route.casefold().strip()
        # In all-mode search a public line like '1' takes precedence over a rail
        # agency's internal route_id. With a mode filter either key is accepted.
        return (
            {k for k in labels if self.routes[k]["route"].casefold() == text}
            or {k for k in labels if _series(k, self.routes[k]).casefold() == text}
            or {k for k in labels if k[1].casefold() == text}
        )


def _board(root: Path, date: str) -> Board:
    if not date:
        from backend.app.services.transit_store import status

        date = status()["default_date"]
    return _active(root, tuple(sorted(services(root, Day.fromisoformat(date)))))


@lru_cache(maxsize=4)
def _active(root: Path, selected: tuple[Route, ...]) -> Board:
    stops, directions, paths = defaultdict(set), defaultdict(set), defaultdict(set)
    aliases = _catalog(root).aliases
    with closing(_open(root)) as db:
        db.execute("CREATE TEMP TABLE running(feed,service,PRIMARY KEY(feed,service))")
        db.executemany("INSERT INTO running VALUES (?,?)", selected)
        lines = {
            (f, r): dict(feed=f, route=label, name=name, mode=mode)
            for f, r, label, name, mode in db.execute("SELECT * FROM routes")
        }
        for f, r, raw, dest in db.execute("""
            SELECT feed,route_id,raw,headsign FROM running CROSS JOIN calls USING(feed,service)
        """):
            uid = aliases[raw]
            stops[uid].add((f, r))
            if dest:
                directions[uid].add(lines[f, r]["route"] + " → " + dest)
        for f, r, shape in db.execute("""
            SELECT feed,route_id,shape FROM patterns JOIN running USING(feed,service)
        """):
            paths[f, shape].add((f, r))
    live = {k: lines[k] for calls in stops.values() for k in calls}
    return Board(selected, live, stops, directions, paths)


def search(root: Path, q: str, mode: str = "", route: str = "", date: str = "") -> dict:
    board, data = _board(root, date), _catalog(root)
    if q.strip().startswith("place:") and mode in {"", "place"} and not route:
        return {"places": [resolve(root, q)], "routes": []}
    key, short, borough, hint = _terms(q)
    active = set() if mode and hint and mode != hint else board.match(mode or hint, route)
    query = q.strip().casefold()
    candidates = []
    for name, ids in data.names.items():
        if short not in name and key not in name and not set(short.split()) <= set(name.split()):
            continue
        rank = (name not in {key, short}, not name.startswith(short))
        for uid in ids:
            place = data.stops[uid]
            if (borough and place.get("borough") != borough) or not active.intersection(
                board.stops.get(uid, ())
            ):
                continue
            candidates.append((*rank, place["mode"] == "bus", place["name"], uid))
    ids = dict.fromkeys(item[-1] for item in sorted(candidates))
    if q.strip() in data.aliases and data.aliases[q.strip()] in board.stops:
        uid = data.aliases[q.strip()]
        if board.stops[uid] & active:
            ids = {uid: None, **ids}
    results = (
        _public_hits(q, prefix=True)[:10] if key and not route and mode in {"", "place"} else []
    )
    results += [
        {**_display(data.stops[uid]), "routes": board.labels(uid)} for uid in list(ids)[:60]
    ]
    lines = {
        (p["mode"], p["route"], p["name"]): p
        for k in sorted(active)
        if (p := board.routes[k])
        and (query in p["route"].casefold() or key in _key(p["name"]) or query == k[1].casefold())
    }
    routes = sorted(
        lines.values(),
        key=lambda p: (
            query != p["route"].casefold(),
            not p["route"].casefold().startswith(query),
            p["route"],
            p["name"],
        ),
    )
    return {"places": results, "routes": routes[:60]}


def station(root: Path, id: str, date: str = "") -> dict:
    data, board = _catalog(root), _board(root, date)
    place = resolve(root, id)
    uid = place["id"]
    if uid not in data.stops:
        raise ValueError("Choose a station or stop")
    feeds = sorted({f for f, _ in board.stops.get(uid, ())})
    transfers = []
    for feed in feeds:
        for target, seconds in data.links.get((feed, uid), ()):
            if labels := board.labels(target):
                text = data.stops[target]["name"] + " · " + ", ".join(labels)
                if seconds:
                    text += f" · {seconds / 60:g} min minimum"
                transfers.append(text)
    return {
        **_display(place),
        "routes": board.labels(uid),
        "feed": ", ".join(feeds) or uid.split(":")[0],
        "edition": root.name,
        "entrances": sum(k == uid for k, *_ in data.entrances),
        "directions": sorted(board.directions.get(uid, ())),
        "transfers": sorted(transfers),
    }


def _distance(a: dict, b: dict) -> float:
    lat, other = math.radians(a["lat"]), math.radians(b["lat"])
    dlon = math.radians(a["lon"] - b["lon"])
    h = math.sin((lat - other) / 2) ** 2 + math.cos(lat) * math.cos(other) * math.sin(dlon / 2) ** 2
    return 12_742_000 * math.asin(math.sqrt(h))


def nearby(root: Path, id: str, date: str = "", mode: str = "", radius: int = 800) -> dict:
    origin, board, data = resolve(root, id), _board(root, date), _catalog(root)
    found = []
    for uid, p in data.stops.items():
        if (mode and p["mode"] != mode) or uid not in board.stops:
            continue
        if abs(p["lat"] - origin["lat"]) > radius / 110_000:
            continue
        distance = _distance(origin, p)
        if distance <= radius:
            found.append(
                {**_display(p), "distance_m": round(distance), "routes": board.labels(uid)}
            )
    found.sort(key=lambda p: (p["distance_m"], p["name"], p["id"]))
    return {"places": found, "note": "Straight-line proximity only, not walking distance."}


def _lines(root: Path, board: Board, wanted: set[Route], bounds: tuple, zoom: int) -> list[dict]:
    # Clip only a display copy, never the route or routing network. Closed branches
    # drop out with their service IDs. Deduplicate opposite identical GTFS shapes.
    detail = "city" if zoom <= 10 else "borough" if zoom <= 13 else "street"
    west, south, east, north = bounds
    viewport = box(*bounds)
    seen = set()
    result = []
    with closing(_open(root)) as db:
        for key, assignments in sorted(board.paths.items()):
            selected = assignments & wanted
            if not selected:
                continue
            row = db.execute(
                f"""SELECT {detail} FROM paths WHERE feed=? AND shape=?
              AND east>=? AND north>=? AND west<=? AND south<=?""",
                (*key, west, south, east, north),
            ).fetchone()
            if not row:
                continue
            path = from_wkb(row[0])
            if not viewport.contains(path):
                path = clip_by_rect(path, *bounds)
            for line in get_parts(path):
                if line.geom_type != "LineString" or line.is_empty:
                    continue
                for route in sorted(selected):
                    item = board.routes[route]
                    identity = item["mode"], item["route"], line.normalize().wkb
                    if identity not in seen:
                        seen.add(identity)
                        feature = dict(
                            mode=item["mode"], route=item["route"], points=line.coords[:]
                        )
                        series = _series(route, item)
                        if series != item["route"]:
                            feature["series"] = series
                        result.append(feature)
    return result


@lru_cache(maxsize=64)
def _patterns(root: Path, services: tuple[Route, ...], routes: tuple[Route, ...]) -> list[dict]:
    """Distinct passenger stop orders; never splice opposite directions or branches."""
    data = _catalog(root)
    with closing(_schedule(root)) as db:
        # Filter trips before the large stop_times join; preserve repeated visits.
        rows = db.execute(
            """
            WITH active AS (
                SELECT feed, trip_id, route_id FROM trips
                SEMI JOIN (SELECT unnest(?) feed, unnest(?) service_id) USING(feed,service_id)
                SEMI JOIN (SELECT unnest(?) feed, unnest(?) route_id) USING(feed,route_id)
            ), patterns AS (
                SELECT feed, route_id, trip_id,
                       list(feed || ':' || coalesce(parent_station, stop_id)
                            ORDER BY stop_sequence::INTEGER) AS calls
                FROM active JOIN stop_times USING (feed, trip_id) JOIN stops USING (feed, stop_id)
                WHERE coalesce(pickup_type, '0')='0' OR coalesce(drop_off_type, '0')='0'
                GROUP BY feed, route_id, trip_id
            ) SELECT calls, count(*) AS runs FROM patterns GROUP BY calls ORDER BY runs DESC, calls
            """,
            [list(column) for keys in (services, routes) for column in zip(*keys, strict=True)],
        ).fetchall()
    patterns = []
    for calls, runs in rows:
        ids = [data.aliases[key] for key in calls]
        patterns.append(
            {
                "ids": ids,
                "from": data.stops[ids[0]]["name"],
                "to": data.stops[ids[-1]]["name"],
                "trips": runs,
            }
        )
    return patterns


def viewport(
    root: Path,
    west: float,
    south: float,
    east: float,
    north: float,
    zoom: int,
    mode: str = "",
    route: str = "",
    date: str = "",
) -> dict:
    data, board = _catalog(root), _board(root, date)
    wanted = board.match(mode, route)
    bounds = west, south, east, north
    lines = {k for k in wanted if route or board.routes[k]["mode"] != "bus"}
    allow_bus = bool(route) or zoom >= (13 if mode == "bus" else 15)
    markers, visible, entrances = [], set(), {}
    complexes = _complexes(root) if mode in {"", "subway", "sir"} else {}
    for uid, keys in board.stops.items():
        p = data.stops[uid]
        if p["mode"] == "bus" and not allow_bus or not keys & wanted:
            continue
        visible.add(uid)
        if west <= p["lon"] <= east and south <= p["lat"] <= north:
            if (
                zoom <= 10
                and not route
                and not (
                    p.get("complex")
                    or len(keys) >= 3
                    or p["mode"] in {"ferry", "lirr", "mnr", "sir"}
                )
            ):
                continue
            marker = {**_display(p), "routes": board.labels(uid)}
            if uid in complexes:
                marker["complex_id"] = complexes[uid]
            markers.append(marker)
    if zoom >= 16:
        for uid, lon, lat, name in data.entrances:
            if uid in visible and west <= lon <= east and south <= lat <= north:
                entrances[lon, lat] = dict(lon=lon, lat=lat, name=name)
    note = "Scheduled service · GTFS shapes" + (" (simplified)" if zoom <= 13 else "")
    if not wanted:
        note = "No published service matches these filters on this date."
    elif mode == "bus" and not allow_bus:
        note = "Choose a bus route or zoom in to see local stops."
    return {
        "places": markers,
        "patterns": _patterns(root, board.selected, tuple(sorted(wanted)))
        if route and wanted
        else [],
        "lines": _lines(root, board, lines, bounds, zoom),
        "entrances": list(entrances.values()),
        "note": note,
    }
