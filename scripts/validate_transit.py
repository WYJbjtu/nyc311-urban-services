"""December 2026 routing acceptance. Run locally against the pinned transit edition.

The timetable oracle reads the publisher ZIPs, not DuckDB, indexed events, the
router calendar, the map catalogue or a model response. No network or writes to
an edition. All dates, stops and hypotheses below are fixed public fixtures.
"""

import csv
import io
import json
import math
import statistics
import time
from collections import Counter, defaultdict
from collections.abc import Iterator
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from zipfile import ZipFile
from zoneinfo import ZoneInfo

NY = ZoneInfo("America/New_York")
WED = "2026-12-23"
# Dates on which this specific MTA publication advertises planned-work coverage.
PLANNED = {date(2026, 12, n) for n in range(23, 30)}
DAYS = "monday tuesday wednesday thursday friday saturday sunday".split()


def check(test: bool, message: object) -> None:
    if not test:
        raise AssertionError(message)


def question(
    a: str,
    b: str,
    modes: str = "subway",
    *,
    day: str = WED,
    at: str = "08:00",
    changes: int = 0,
    walk: int = 0,
    typical: bool = False,
) -> dict:
    return dict(
        origin=a,
        destination=b,
        date=day,
        time=at,
        modes=modes.split(),
        max_transfers=changes,
        walk_m=walk,
        typical=typical,
    )


CASES = {
    "express": question("subway:701", "subway:723"),
    "local-only": question("subway:701", "subway:709"),
    "bronx-brooklyn": question("subway:401", "subway:423"),
    "regular": question("subway:701", "subway:723", typical=True),
    "after-supplement": question("subway:701", "subway:723", day="2026-12-30"),
    "weekend": question("subway:701", "subway:723", day="2026-12-26"),
    "holiday": question("subway:701", "subway:723", day="2026-12-25"),
    "overnight": question("subway:117", "subway:127", day="2026-12-24", at="00:00"),
    "spring": question("subway:117", "subway:127", day="2027-03-14", at="03:05"),
    "fall": question("subway:117", "subway:127", day="2026-11-01", at="00:50"),
    "sir": question("subway:S09", "subway:S31", "sir"),
    "si-ferry": question("siferry:stgeorge", "siferry:whitehall", "ferry"),
    "holiday-ferry": question("siferry:stgeorge", "siferry:whitehall", "ferry", day="2026-12-25"),
    "nyc-ferry": question("ferry:19", "ferry:87", "ferry"),
    "rockaway-shuttle": question("ferry:62", "ferry:16", "bus"),
    "rail-ny": question("lirr:56", "lirr:237", "lirr"),
    "rail-ct": question("mnr:124", "mnr:1", "mnr"),
    "mta-bus": question("mtabs:150038", "mtabs:104531", "bus"),
    "bx": question("bronx:802025", "bronx:404144", "bus"),
    "bk": question("brooklyn:307441", "brooklyn:300183", "bus"),
    "qn": question("queens:505243", "queens:505261", "bus"),
    # Two public stops on the same express trip; only one operation is legal.
    "no-drop": question("queens:700905", "queens:505446", "bus", at="06:35"),
    "no-pickup": question("queens:502490", "queens:551669", "bus", at="16:55"),
    "si": question("staten:202740", "staten:801069", "bus"),
    "mn": question("manhattan:405312", "manhattan:401977", "bus"),
    "no-direct": question("subway:701", "subway:117"),
    "no-boats": question("ferry:62", "ferry:16", "ferry"),
    "no-calendar": question("subway:701", "subway:723", day="2030-01-01"),
    "complex": question("subway:701", "subway:117", changes=1),
    "timed": question("lirr:349", "lirr:164", "lirr", at="07:25", changes=1),
    "bus-subway": question("brooklyn:307441", "subway:D24", "bus subway", changes=1),
    "ferry-subway": question("siferry:stgeorge", "subway:117", "ferry subway", changes=1),
    "rail-subway": question("lirr:102", "subway:127", "lirr subway", changes=1),
    "sir-ferry": question("subway:S09", "siferry:whitehall", "sir ferry", changes=1),
    "bridge": question("subway:A40", "subway:640", "ferry", walk=2300),
    "no-shortcut": question("subway:B06", "subway:B08", "ferry", walk=2500),
    "campus": question("Flushing", "NYU Tandon", changes=3, walk=1000),
}


def service_epoch(day: date, hms: str) -> int:
    h, m, s = map(int, hms.split(":"))
    noon = datetime(day.year, day.month, day.day, 12, tzinfo=NY).astimezone(UTC)
    return int((noon + timedelta(hours=h - 12, minutes=m, seconds=s)).timestamp())


def start(q: dict) -> int:
    return int(datetime.fromisoformat(q["date"] + "T" + q["time"]).replace(tzinfo=NY).timestamp())


def rows(z: ZipFile, name: str) -> Iterator[dict]:
    if name + ".txt" in z.namelist():
        with io.TextIOWrapper(z.open(name + ".txt"), encoding="utf-8-sig", newline="") as stream:
            yield from csv.DictReader(stream)


def vehicle(route: dict) -> str:
    if route["route_type"] == "2":
        return {"subway": "sir", "mnr": "mnr", "lirr": "lirr"}[route["source"]]
    return {"1": "subway", "3": "bus", "711": "bus", "4": "ferry"}[route["route_type"]]


class Original:
    """Keep calls only at test stops and on claimed trips; stream one ZIP at a time."""

    def __init__(self, root: Path, feed: str, trips: set[str], stations: set[str]) -> None:
        self.feed = feed
        canonical = "subway" if feed == "supplement" else feed
        self.by_stop = defaultdict(list)
        self.calls = {}
        self.trips = {}
        with ZipFile(root / "raw" / f"{feed}.zip") as z:
            self.week = {r["service_id"]: r for r in rows(z, "calendar")}
            self.exceptions = {
                (r["service_id"], r["date"]): r["exception_type"] for r in rows(z, "calendar_dates")
            }
            self.rules = {
                (
                    r["from_stop_id"],
                    r["to_stop_id"],
                    r.get("from_trip_id", ""),
                    r.get("to_trip_id", ""),
                ): r
                for r in rows(z, "transfers")
            }
            check(not list(rows(z, "frequencies")), "This oracle requires explicit trips")
            self.routes = {r["route_id"]: dict(r, source=canonical) for r in rows(z, "routes")}
            parents = {
                r["stop_id"]: canonical + ":" + (r.get("parent_station") or r["stop_id"])
                for r in rows(z, "stops")
            }
            watched = {k for k, v in parents.items() if v in stations}
            with io.TextIOWrapper(z.open("stop_times.txt"), encoding="utf-8-sig") as stream:
                reader = csv.reader(stream)
                fields = next(reader)
                si, ti = fields.index("stop_id"), fields.index("trip_id")
                observed = set()
                for data in reader:
                    if data[si] not in watched and data[ti] not in trips:
                        continue
                    row = dict(zip(fields, data, strict=True))
                    row["public"] = parents[data[si]]
                    observed.add(data[ti])
                    key = data[ti], int(row["stop_sequence"])
                    check(key not in self.calls, key)
                    self.calls[key] = row
                    self.by_stop[row["public"], data[ti]].append(row)
            self.trips = {t["trip_id"]: t for t in rows(z, "trips") if t["trip_id"] in observed}
            shapes = {self.trips[k]["shape_id"] for k in trips}
            self.shapes = defaultdict(list)
            for p in rows(z, "shapes"):
                if p["shape_id"] in shapes:
                    self.shapes[p["shape_id"]].append(
                        (
                            int(p["shape_pt_sequence"]),
                            float(p["shape_pt_lon"]),
                            float(p["shape_pt_lat"]),
                        )
                    )

    def active(self, service: str, day: date, typical: bool) -> bool:
        if self.feed in {"subway", "supplement"}:
            if (self.feed == "supplement") != (day in PLANNED and not typical):
                return False
        value = day.strftime("%Y%m%d")
        if (kind := self.exceptions.get((service, value))) is not None:
            return kind == "1"
        rule = self.week.get(service)
        return bool(
            rule
            and rule["start_date"] <= value <= rule["end_date"]
            and rule[DAYS[day.weekday()]] == "1"
        )

    def direct(self, q: dict, *, enforce: bool = True) -> Iterator[tuple[int, int, str]]:
        """Brute-force, zero-footpath, zero-transfer options; no route graph."""
        depart = start(q)
        for delta in (-1, 0, 1):
            day = date.fromisoformat(q["date"]) + timedelta(days=delta)
            for key, t in self.trips.items():
                ends = self.by_stop.get((q["destination"], key))
                if not ends or vehicle(self.routes[t["route_id"]]) not in q["modes"]:
                    continue
                if not self.active(t["service_id"], day, q["typical"]):
                    continue
                for a in self.by_stop.get((q["origin"], key), []):
                    if enforce and a.get("pickup_type") not in {"0", "", None}:
                        continue
                    board = service_epoch(day, a["departure_time"])
                    if board < depart:
                        continue
                    for b in ends:
                        if enforce and b.get("drop_off_type") not in {"0", "", None}:
                            continue
                        if int(a["stop_sequence"]) < int(b["stop_sequence"]):
                            arrive = service_epoch(day, b["arrival_time"])
                            if 0 <= arrive - depart <= 14400:
                                yield board, arrive, key

    def interchange(self, q: dict, alight: str, board: str) -> int:
        """Independent two-leg join at a specified pair of official stops."""
        pair = alight.partition(":")[2], board.partition(":")[2]
        one = list(self.direct(dict(q, destination=alight)))
        two = list(self.direct(dict(q, origin=board)))
        options = []
        for _, arrival, t1 in one:
            for departure, finish, t2 in two:
                rule = self.rules.get((*pair, t1, t2)) or self.rules[(*pair, "", "")]
                if (
                    rule["transfer_type"] != "3"
                    and t1 != t2
                    and arrival + int(rule["min_transfer_time"] or 0) <= departure
                ):
                    options.append(finish - start(q))
        return min(options)

    def ride(self, q: dict, leg: dict) -> None:
        day = date.fromisoformat(leg["service_date"])
        key = leg["trip_id"]
        trip = self.trips[key]
        route = self.routes[trip["route_id"]]
        check(leg["mode"] == vehicle(route) and leg["mode"] in q["modes"], key)
        check(leg["route"] == (route.get("route_short_name") or route["route_long_name"]), key)
        check(
            leg["service_id"] == trip["service_id"]
            and self.active(trip["service_id"], day, q["typical"]),
            key,
        )
        a, b = self.calls[key, leg["from_sequence"]], self.calls[key, leg["to_sequence"]]
        check(
            leg["from_sequence"] < leg["to_sequence"]
            and a["public"] == leg["from_id"]
            and b["public"] == leg["to_id"],
            key,
        )
        check(
            a.get("pickup_type") in {"0", "", None} and b.get("drop_off_type") in {"0", "", None},
            key,
        )
        check(service_epoch(day, a["departure_time"]) == leg["departure_epoch"], (key, a))
        check(service_epoch(day, b["arrival_time"]) == leg["arrival_epoch"], (key, b))
        if leg["geometry"] == "GTFS shape":
            # Follow source sequence (not just a bounding box); tolerate output rounding.
            points = iter(sorted(self.shapes[trip["shape_id"]]))
            check(len(leg["points"]) >= 2, key)
            for x, y in leg["points"]:
                check(any(max(abs(x - u), abs(y - v)) < 1e-6 for _, u, v in points), key)
        else:
            check("Approximate" in leg["geometry"], key)

    def transfer(self, before: dict, after: dict, counts: Counter) -> None:
        pair = before["to_id"].split(":")[1], after["from_id"].split(":")[1]
        rule = self.rules.get((*pair, before["trip_id"], after["trip_id"])) or self.rules.get(
            (*pair, "", "")
        )
        if not rule:
            return
        elapsed = after["departure_epoch"] - before["arrival_epoch"]
        check(rule["transfer_type"] != "3" and elapsed >= int(rule["min_transfer_time"] or 0), rule)
        counts["rule_" + rule["transfer_type"]] += 1


def length(points: list) -> float:
    return sum(
        math.hypot((x - u) * 84500, (y - v) * 111050)
        for (x, y), (u, v) in zip(points, points[1:], strict=False)
    )


def inspect(q: dict, item: dict, source: dict[str, Original], counts: Counter) -> None:
    now = start(q)
    check(now == item["departure_epoch"], q)
    previous = None
    ride = walk = wait = boardings = 0
    for leg in item["legs"]:
        dep, arr = leg["departure_epoch"], leg["arrival_epoch"]
        check(now <= dep <= arr and dep - now == leg["wait_s"] and arr - dep == leg["seconds"], q)
        for stamp, field in ((dep, "departure"), (arr, "arrival")):
            check(datetime.fromtimestamp(stamp, NY).strftime("%H:%M:%S") == leg[field], q)
        wait += dep - now
        now = arr
        if leg["mode"] == "walk":
            walk += leg["seconds"]
            if leg["geometry"].startswith("OSM"):
                # The street path must fit the charged time at 1.25 m/s. The
                # delta can include platform allowances, not faster-than-walking jumps.
                check(
                    len(leg["points"]) >= 2 and length(leg["points"]) <= 1.25 * leg["seconds"] + 2,
                    q,
                )
                counts["street_walks"] += 1
            else:
                check(leg["geometry"].startswith("GTFS") and not leg["points"], q)
                counts["indoor"] += 1
        else:
            ride += leg["seconds"]
            boardings += 1
            published = source[leg["feed"]]
            published.ride(q, leg)
            if previous and previous["feed"] == leg["feed"]:
                published.transfer(previous, leg, counts)
            previous = leg
            counts["rides"] += 1
            counts[leg["geometry"]] += 1
    check(
        now == item["arrival_epoch"] and now - start(q) == item["seconds"] == ride + walk + wait, q
    )
    check(max(0, boardings - 1) == item["transfers"] <= q["max_transfers"], q)
    for key, seconds in [
        ("minutes", item["seconds"]),
        ("ride_min", ride),
        ("walk_min", walk),
        ("wait_min", wait),
    ]:
        check(item[key] == round(seconds / 60, 2), q)
    counts["itineraries"] += 1


def comparisons(source: dict[str, Original]) -> dict:
    from backend.app.services import transit

    output = {}
    origins = ["subway:701", "subway:709", "subway:S09"]
    for day in (WED, "2026-12-26"):
        options = question(origins[0], "subway:723", day=day, typical=True)
        del options["origin"]
        batch = transit.compare(**options, origins=origins, limit_min=33)
        check(batch["checked"] == len(batch["rows"]) == 3, day)
        for row in batch["rows"]:
            values = []
            for at in ("08:00", "08:15", "08:30"):
                q = dict(options, origin=row["origin"]["id"], time=at)
                times = [end - start(q) for _, end, _ in source["subway"].direct(q)]
                values.append(round(min(times) / 60, 2) if times else None)
            check(values == row["samples"], row)
            complete = None not in values
            check(row["median"] == (statistics.median(values) if complete else None), row)
            check(row["within"] == (complete and max(values) <= 33), row)
        output[day] = batch
    for day, clock in [("2027-03-14", "02:30"), ("2026-11-01", "01:30")]:
        try:
            transit.journey(**question("subway:117", "subway:127", day=day, at=clock))
        except ValueError as exc:
            check("New York" in str(exc), exc)
        else:
            raise AssertionError("Unexpected DST ambiguity")
    included = set()
    for threshold in (40, 50):
        before = time.perf_counter()
        batch = transit.compare(
            destination="Columbia University",
            date=WED,
            time="08:00",
            typical=True,
            limit_min=threshold,
        )
        elapsed = round((time.perf_counter() - before) * 1000, 2)
        for row in batch["rows"]:
            check(
                row["within"]
                and len(row["samples"]) == 3
                and max(row["samples"]) == row["max"] <= threshold
                and statistics.median(row["samples"]) == row["median"],
                row,
            )
        areas = {r["area"] for r in batch["rows"]}
        check(included < areas and len(areas) == len(batch["rows"]), threshold)
        included = areas
        output[str(threshold)] = dict(batch, ms=elapsed)
    return output


def raw_checks(root: Path, results: dict) -> tuple[dict, dict]:
    wanted = defaultdict(set)
    for result in results.values():
        for item in result["journeys"]:
            for leg in item["legs"]:
                if leg["mode"] != "walk":
                    wanted[leg["feed"]].add(leg["trip_id"])
    stops = {q[k] for q in CASES.values() for k in ["origin", "destination"]} | {"subway:725"}
    source = {
        path.stem: Original(root, path.stem, wanted[path.stem], stops)
        for path in sorted((root / "raw").glob("*.zip"))
    }
    counts = Counter()
    for case, q in CASES.items():
        items = results[case]["journeys"]
        if not q["max_transfers"] and not q["walk_m"]:
            possible = (end - start(q) for src in source.values() for _, end, _ in src.direct(q))
            best = min(possible, default=None)
            check(
                best == (items[0]["seconds"] if items else None),
                (case, best, items and items[0]["seconds"]),
            )
            counts["direct_minima" if items else "no_direct"] += 1
            if case in {"no-pickup", "no-drop"}:
                check(any(source["queens"].direct(q, enforce=False)), case)
        check(bool(items) == (not case.startswith("no-")), case)
        for item in items:
            inspect(q, item, source, counts)
    for case, feed, a, b in [
        ("complex", "supplement", "subway:725", "subway:127"),
        ("timed", "lirr", "lirr:102", "lirr:102"),
    ]:
        value = source[feed].interchange(CASES[case], a, b)
        check(value == results[case]["journeys"][0]["seconds"], (case, value))
        counts["interchange_minima"] += 1
    express = results["express"]["journeys"]
    check({j["legs"][0]["route"] for j in express} == {"7", "7X"}, "Missing local/express options")
    check(results["overnight"]["journeys"][0]["legs"][0]["service_date"] == WED, "No late trip")
    return dict(counts), comparisons(source)


def pedestrian_checks(root: Path) -> dict:
    from backend.app.services.transit_walk import Walk

    network = Walk(root)
    island, manhattan = "subway:B06", "subway:B08"
    check(all(network.access.get(k) for k in [island, manhattan]), "Unsnapped barrier fixture")
    check(network.direct(island, manhattan, 5000) is None, "False East River crossing")
    a, b = "subway:A40", "subway:640"
    path = network.geometry(a, b)
    duration = network.direct(a, b, 2500)
    check(
        duration is not None
        and 1900 < length(path) < 2500
        and abs(duration * 1.25 - length(path)) < 2,
        "Bridge path missing or too short",
    )
    return dict(island_within_5000m=False, bridge_seconds=duration, bridge_m=round(length(path), 1))


def main() -> None:
    from backend.app.services import transit, transit_store

    root = transit_store.active()
    check(
        root.name.startswith("20261223T"), "Date-specific fixtures require 23 December 2026 feeds"
    )
    folder = Path(__file__).resolve().parents[1] / ".local/phase3a-validation"
    folder.mkdir(mode=0o700, exist_ok=True)
    path = folder / (datetime.now(UTC).strftime("%Y%m%dT%H%M%S.%fZ") + ".json")
    results = {}
    receipt = dict(edition=root.name, inputs=CASES, results=results, ms={}, passed=False)
    print(path, flush=True)
    try:
        for case, q in CASES.items():
            t = time.perf_counter()
            result = transit.journey(**q)
            receipt["ms"][case] = round((time.perf_counter() - t) * 1000, 2)
            results[case] = result
            print(
                case,
                [
                    (x["seconds"], [leg["route"] or "walk" for leg in x["legs"]])
                    for x in result["journeys"]
                ],
                flush=True,
            )
        receipt["checks"], receipt["comparisons"] = raw_checks(root, results)
        receipt["walks"] = pedestrian_checks(root)
        receipt["timing_median_ms"] = statistics.median(receipt["ms"].values())
        receipt["passed"] = True
        print(receipt["checks"], receipt["walks"])
    except Exception as exc:
        receipt["failure"] = str(exc)
        raise
    finally:
        with path.open("x") as file:
            json.dump(receipt, file, separators=(",", ":"))


if __name__ == "__main__":
    main()
