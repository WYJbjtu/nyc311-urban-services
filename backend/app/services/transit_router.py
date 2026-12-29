"""In-memory views of validated numerical arrays; one destination profile per request."""

import json
import math
import sqlite3
import subprocess
from collections import defaultdict
from contextlib import closing
from dataclasses import dataclass
from datetime import date, datetime
from functools import lru_cache
from pathlib import Path
from threading import BoundedSemaphore

import numpy as np

from backend.app.db.edition import sha256, stamp
from backend.app.schemas.transit import Travel
from backend.app.services import transit_dates
from backend.app.services.transit_walk import Endpoint, Walk

HORIZON = 4 * 3600
CONCURRENT = BoundedSemaphore(2)


def minutes(seconds: int) -> float:
    return round(seconds / 60, 2)


def clock(epoch: int) -> str:
    return datetime.fromtimestamp(epoch, transit_dates.NY).strftime("%H:%M:%S")


def endpoint(place: dict) -> Endpoint:
    if place["mode"] == "place":
        return (place["lon"], place["lat"])
    return place["id"]


@dataclass(frozen=True)
class Ride:
    trip: int
    shift: int
    board: int
    alight: int


@dataclass(frozen=True)
class Candidate:
    seconds: int
    walk: int
    rides: tuple[Ride, ...]

    @property
    def transfers(self) -> int:
        return max(0, len(self.rides) - 1)

    def rank(self, preference: str) -> tuple:
        if preference == "fewer_transfers":
            return self.transfers, self.seconds, self.walk
        extra = 2 * self.walk if preference == "less_walking" else 0
        return self.seconds + extra, self.transfers, self.walk


def _array(folder: Path, key: str, width: int) -> np.ndarray:
    return np.memmap(folder / key, dtype="<i4", mode="r").reshape((-1, width))


class Network:
    def __init__(self, root: Path) -> None:
        self.root = root
        self.folder = root / "routing"
        self.program = root / "route-scan"
        self.identity = stamp(self.program)
        meta = json.loads((self.folder / "meta.json").read_bytes())
        self.services = [tuple(row) for row in meta["services"]]
        self.modes = meta["modes"]
        self.shuttle = set(meta.get("shuttle", []))
        self.timed = (
            {tuple(row) for row in _array(self.folder, "timed", 3)}
            if (self.folder / "timed").stat().st_size
            else set()
        )
        self.ids = list(meta["stops"])
        self.index = {key: i for i, key in enumerate(self.ids)}
        self.names = [row[0] for row in meta["stops"].values()]
        self.xy = np.array([row[1:] for row in meta["stops"].values()])
        self.calls = _array(self.folder, "calls", 5)
        self.trips = _array(self.folder, "trips", 6)
        self.links = {
            (int(a), int(b)): (int(walk), int(required))
            for a, b, walk, required in _array(self.folder, "links", 4)
        }
        self.internal = {tuple(p) for p in json.loads((self.folder / "internal.json").read_bytes())}
        self.walk = Walk(root)

    def access(self, place: dict, meters: int) -> dict[int, int]:
        point = endpoint(place)
        seen = self.walk.paths(point, meters) if meters else {}
        costs = {}
        for key, duration in seen.items():
            idx = self.index[key]
            # Includes a platform / boarding allowance when walking in from the street.
            costs[idx] = duration + (0 if key in self.shuttle else self.allowance(key))
        if isinstance(point, str):
            costs[self.index[point]] = 0  # user selected a stop, starts there ready to board
        return costs

    @staticmethod
    def allowance(key: str) -> int:
        return {"subway": 90, "mnr": 150, "lirr": 150, "siferry": 180, "ferry": 180}.get(
            key.partition(":")[0], 0
        )

    def scan(
        self,
        query: Travel,
        day: date,
        epoch: int,
        origins: list[dict],
        destination: dict,
        samples: int,
        typical: bool,
    ) -> dict[tuple[int, int], list[Candidate]]:
        departures = transit_dates.service_offsets(self.root, day, epoch, typical)
        mask = sum(1 << i for i, m in enumerate(self.modes) if not query.modes or m in query.modes)
        config = [
            len(self.ids),
            mask,
            query.max_transfers + 1,
            2 if query.preference == "less_walking" else 0,
            samples,
            int(samples == 1),
            HORIZON,
            len(self.services),
        ]
        for svc in self.services:
            shifts = departures.get(svc, [])
            config.extend((len(shifts), *shifts))

        def add(place: dict) -> None:
            access = self.access(place, query.walk_m)
            config.append(len(access))
            for idx, seconds in sorted(access.items()):
                config.extend((idx, seconds))

        add(destination)
        config.append(len(origins))
        for place in origins:
            add(place)
        if stamp(self.program) != self.identity:
            raise OSError("Planner changed; verify edition")
        proc = subprocess.run(
            [str(self.program)],
            cwd=self.folder,
            input=" ".join(map(str, config)),
            text=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            env={},
            check=True,
            timeout=20,
        )
        results = defaultdict(list)
        for line in proc.stdout.splitlines():
            a, sample, finish, walk, *legs = map(int, line.split())
            rides = tuple(Ride(*row) for row in zip(*[iter(legs)] * 4, strict=True))
            if len({(leg.trip, leg.shift) for leg in rides}) < len(rides):
                continue
            results[a, sample].append(Candidate(finish - 900 * sample, walk, rides))
        for i, place in enumerate(origins):
            # Straight line is a cheap rejection bound ONLY. The distance and duration
            # of any accepted walk must come from the same street graph as transfers.
            distance = math.hypot(
                (place["lon"] - destination["lon"]) * 84500,
                (place["lat"] - destination["lat"]) * 111050,
            )
            if query.walk_m and distance < query.walk_m + 700:
                sec = self.walk.direct(endpoint(place), endpoint(destination), query.walk_m)
                if sec is not None:
                    for s in range(samples):
                        results[i, s].append(Candidate(sec, sec, ()))
            for s in range(samples):
                results[i, s].sort(key=lambda p: p.rank(query.preference))
        return results

    def db(self) -> sqlite3.Connection:
        return sqlite3.connect(
            (self.folder / "detail.sqlite").as_uri() + "?mode=ro&immutable=1", uri=True
        )

    def geometry(
        self, db: sqlite3.Connection, ride: Ride, feed: str, shape: str
    ) -> tuple[list, str]:
        stops = self.xy[self.calls[ride.board : ride.alight + 1, 0]]
        row = db.execute(
            "SELECT points FROM shapes WHERE feed=? AND shape=?", (feed, shape)
        ).fetchone()
        if row:
            line = np.frombuffer(row[0], dtype="<f8").reshape((-1, 2))
            # Snap ALL intervening calls in direction of travel. A loop, diversion or
            # unmatched shape must not silently draw the wrong side of a route.
            start = previous = 0
            scale = np.array([84500, 111050])
            for i, point in enumerate(stops):
                delta = (line[previous:] - point) * scale
                distance = np.sum(delta * delta, axis=1)
                best = int(np.argmin(distance))
                if distance[best] > 300**2:
                    break
                previous += best
                if i == 0:
                    start = previous
            else:
                if previous > start:
                    return line[start : previous + 1].round(6).tolist(), "GTFS shape"
        return stops.round(6).tolist(), "Approximate · scheduled stop sequence, not track geometry"

    def options(self, candidates: list[Candidate]) -> list[Candidate]:
        # Prefer distinct services to three identical departures. Do not pad results
        # with pointless transfers that lose on both elapsed time and walking.
        result, later, seen = [], [], set()
        for item in candidates:
            if (
                result
                and item.seconds > result[0].seconds + 1800
                and item.transfers >= result[0].transfers
            ):
                continue
            signature = tuple(self.trips[ride.trip, 4] for ride in item.rides)
            if item.rides and any(
                earlier.rides
                and earlier.rides[0].trip == item.rides[0].trip
                and earlier.seconds == item.seconds
                and earlier.transfers == item.transfers
                for earlier in result + later
            ):
                continue
            if any(
                earlier.seconds <= item.seconds
                and earlier.walk <= item.walk
                and earlier.transfers < item.transfers
                for earlier in result
            ):
                continue
            if signature in seen:
                later.append(item)
            else:
                result.append(item)
                seen.add(signature)
            if len(result) == 3:
                break
        return (result + later)[:3]

    def itinerary(self, item: Candidate, epoch: int, a: dict, b: dict, meters: int) -> dict:
        now = epoch
        walk = waits = rides = 0
        legs = []
        previous, last_trip = None, None
        name = a["name"]
        source = endpoint(a)

        def leg(
            mode: str,
            dest: str,
            begin: int,
            end: int,
            points: list,
            geometry: str,
            route: str = "",
            headsign: str = "",
            **details: object,
        ) -> None:
            nonlocal now, name, walk, waits, rides
            if not now <= begin <= end:
                raise OSError("Timetable reconstruction failed")
            waits += begin - now
            if mode == "walk":
                walk += end - begin
            else:
                rides += end - begin
            legs.append(
                {
                    "mode": mode,
                    "route": route,
                    "from_name": name,
                    "to_name": dest,
                    "headsign": headsign,
                    "departure": clock(begin),
                    "arrival": clock(end),
                    "departure_epoch": begin,
                    "arrival_epoch": end,
                    "seconds": end - begin,
                    "minutes": minutes(end - begin),
                    "wait_min": minutes(begin - now),
                    "wait_s": begin - now,
                    "points": points,
                    "geometry": geometry,
                    **details,
                }
            )
            now, name = end, dest

        def foot(dest: Endpoint, dest_name: str, duration: int, internal: bool = False) -> None:
            if duration or not item.rides:
                points = [] if internal else self.walk.geometry(source, dest)
                label = (
                    "GTFS station connection · indoor path unavailable"
                    if internal
                    else "OSM footways · short snap connectors and station time estimated"
                )
                leg("walk", dest_name, now, now + duration, points, label)

        with closing(self.db()) as db:
            for ride in item.rides:
                start, _, dep, boarding, seq = map(int, self.calls[ride.board])
                end, arr, _, alighting, last = map(int, self.calls[ride.alight])
                board_time = epoch + ride.shift + dep
                if not boarding & 1 or not alighting & 2 or ride.alight <= ride.board:
                    raise OSError("Invalid boarding in planner output")
                if previous is None:
                    foot(self.ids[start], self.names[start], self.access(a, meters)[start])
                elif (previous, start) in self.links:
                    duration, minimum = self.links[previous, start]
                    guaranteed = previous == start and (start, last_trip, ride.trip) in self.timed
                    if board_time < now + minimum and not guaranteed:
                        raise OSError("Transfer time unavailable")
                    foot(
                        self.ids[start],
                        self.names[start],
                        duration,
                        (previous, start) in self.internal,
                    )
                else:
                    raise OSError("Missing footpath")
                feed, trip, route, headsign, shape, service = db.execute(
                    "SELECT feed,trip,route,headsign,shape,service FROM rides WHERE id=?",
                    (ride.trip,),
                ).fetchone()
                points, label = self.geometry(db, ride, feed, shape)
                _, mask, _, _, _, shift = map(int, self.trips[ride.trip])
                day = datetime.fromtimestamp(epoch + ride.shift - shift + 43200, transit_dates.NY)
                leg(
                    self.modes[mask.bit_length() - 1],
                    self.names[end],
                    board_time,
                    epoch + ride.shift + arr,
                    points,
                    label,
                    route,
                    headsign or self.names[end],
                    from_id=self.ids[start],
                    to_id=self.ids[end],
                    feed=feed,
                    trip_id=trip,
                    from_sequence=seq,
                    to_sequence=last,
                    service_date=day.date().isoformat(),
                    service_id=service,
                )
                source, previous, last_trip = self.ids[end], end, ride.trip
        duration = self.access(b, meters)[previous] if previous is not None else item.walk
        foot(endpoint(b), b["name"], duration)
        if now - epoch != item.seconds or walk != item.walk or walk + waits + rides != item.seconds:
            raise OSError("Inconsistent elapsed time")
        return {
            "minutes": minutes(item.seconds),
            "seconds": item.seconds,
            "walk_min": minutes(walk),
            "wait_min": minutes(waits),
            "ride_min": minutes(rides),
            "transfers": item.transfers,
            "departure": clock(epoch),
            "arrival": clock(now),
            "legs": legs,
            "departure_epoch": epoch,
            "arrival_epoch": now,
            "arrival_date": datetime.fromtimestamp(now, transit_dates.NY).date().isoformat(),
        }


@lru_cache(maxsize=2)
def network(root: Path) -> Network:
    from backend.app.services.transit_store import artifact_digest

    if sha256(root / "route-scan") != artifact_digest(root, "route-scan"):
        raise OSError("Unauthenticated transit planner")
    return Network(root)
