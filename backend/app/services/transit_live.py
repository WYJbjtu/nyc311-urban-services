"""Read-only live context for a selected station or line, never a routing input."""

import csv
import io
import re
import time
import zipfile
from collections import defaultdict
from contextlib import closing
from dataclasses import dataclass
from datetime import datetime
from functools import lru_cache
from pathlib import Path
from zoneinfo import ZoneInfo

from google.protobuf.message import Message
from google.protobuf.unknown_fields import UnknownFieldSet
from google.transit import gtfs_realtime_pb2 as gtfs

from backend.app.db.edition import sha256
from backend.app.services import transit_geo, transit_store
from backend.app.services import transit_live_feeds as feeds

NY = ZoneInfo("America/New_York")
AGENCIES = {"MTASBWY": "subway", "LI": "lirr", "MNR": "mnr", "MTA NYCT": "bus", "MTABC": "bus"}
TRIP_FEEDS = {line: key for key, group in feeds.SUBWAY.items() for line in group.split()}
Line = tuple[str, str]


class SelectionError(ValueError):
    pass


def _bus_id(raw: str) -> str:
    return raw.removeprefix("MTA NYCT_").removeprefix("MTABC_")


@dataclass
class Catalog:
    labels: dict[Line, str]
    stops: dict[tuple[str, str], str]
    serving: dict[str, set[Line]]

    def station(self, network: str, raw: str) -> str | None:
        return self.stops.get((network, _bus_id(raw) if network == "bus" else raw))

    def line(self, network: str, raw: str) -> Line:
        return network, _bus_id(raw) if network == "bus" else raw

    def select(self, station: str | None, route: str | None) -> set[Line]:
        if not station and not route:
            raise SelectionError("Choose a station or route")
        if station and station not in self.serving:
            raise SelectionError("Choose a passenger station from Search")
        lines = self.serving[station] if station else set(self.labels)
        if route:
            lines = {key for key in lines if self.labels[key].casefold() == route.casefold()}
            if not lines:
                raise SelectionError("Choose a route serving this selection")
            if len(lines) > 1:
                raise SelectionError("Several routes share this label. Choose a station as well.")
        return lines


@lru_cache(maxsize=2)
def _catalog(root: Path) -> Catalog:
    # Use all passenger calls in the edition, not the routes of an arbitrary
    # service day. A static frequency or calendar is not evidence of live service.
    labels = {}
    serving = defaultdict(set)
    identifiers = defaultdict(set)
    with closing(transit_geo._open(root)) as db:
        for feed, route_id, label, mode, raw, uid in db.execute("""
            SELECT DISTINCT feed,route_id,label,mode,raw,id FROM calls
            JOIN routes USING(feed,route_id) JOIN aliases USING(raw)
        """):
            network = "subway" if feed == "supplement" else feed
            if mode == "bus" and network != "ferry":
                network = "bus"
            line = network, route_id
            labels[line] = label
            serving[uid].add(line)
            identifiers[network, raw.split(":", 1)[1]].add(uid)
    # The atlas intentionally collapses subway platforms onto parent stations.
    # Restore *published* aliases rather than trimming putative suffixes from IDs.
    source = root / "raw/subway.zip"
    if transit_store.artifact_digest(root, "raw/subway.zip") != sha256(source):
        raise OSError("Unverified subway stop aliases")
    with zipfile.ZipFile(source) as file, file.open("stops.txt") as member:
        for row in csv.DictReader(io.TextIOWrapper(member, encoding="utf-8-sig")):
            if parent := row.get("parent_station"):
                identifiers["subway", row["stop_id"]].update(identifiers["subway", parent])
    # The same raw bus stop id can occur in multiple operator files. Only accept
    # it where the atlas actually resolved them to a single passenger stop.
    return Catalog(
        labels, {key: next(iter(ids)) for key, ids in identifiers.items() if len(ids) == 1}, serving
    )


def _sources(lines: set[Line], station: str | None) -> set[str]:
    result = set()
    for network, route_id in lines:
        if network == "subway":
            if route_id in TRIP_FEEDS:
                result.add(TRIP_FEEDS[route_id])
            if station:
                result.update(("equipment", "outages"))
        elif network in {"mnr", "lirr", "bus"}:
            result.add(network)
        else:
            continue
        result.add("alerts")
    return result


def _known_relationship(message: Message) -> bool:
    # Proto2 puts a future, unknown enum in the unknown-field set and returns the
    # default SCHEDULED value. Don't turn such a field into a prediction.
    tag = message.DESCRIPTOR.fields_by_name["schedule_relationship"].number
    return not any(field.field_number == tag for field in UnknownFieldSet(message))


def _trips(
    key: str,
    payload: Message,
    now: float,
    catalog: Catalog,
    lines: set[Line],
    result: dict,
) -> None:
    station = result["station"]
    network = feeds.SOURCES[key].network
    for entity in payload.entity:
        if not entity.HasField("trip_update"):
            continue
        update = entity.trip_update
        trip = update.trip
        line = catalog.line(network, trip.route_id)
        if line not in lines or not trip.trip_id or not _known_relationship(trip):
            continue
        if update.HasField("timestamp") and not -5 <= now - update.timestamp <= 60:
            continue
        info = {"feed": key, "route": catalog.labels[line], "trip_id": trip.trip_id}
        if trip.schedule_relationship == gtfs.TripDescriptor.CANCELED:
            # A provider trip identifier is not automatically a scheduled trip.
            # Absent explicit stops, only report a route-level cancellation.
            if not station or any(
                catalog.station(network, s.stop_id) == station for s in update.stop_time_update
            ):
                result["cancellations"].append({**info, "service_date": trip.start_date or None})
            continue
        if not station:
            continue
        nyct = trip.Extensions[feeds.EXT["NyctTrip"]]
        if nyct.HasField("is_assigned") and not nyct.is_assigned:
            continue
        for event in update.stop_time_update:
            if (
                catalog.station(network, event.stop_id) != station
                or not _known_relationship(event)
                or event.schedule_relationship in (event.SKIPPED, event.NO_DATA)
            ):
                continue
            # Only absolute, future provider predictions. Neither delay-only
            # fields nor the static timetable are projected onto the clock.
            arrival = event.arrival.time
            departure = event.departure.time
            if arrival and departure and departure < arrival:
                continue
            times = {
                field: feeds.iso(value) if now <= value <= now + 7200 else None
                for field, value in (("arrival", arrival), ("departure", departure))
            }
            if not any(times.values()):
                continue
            track = None
            if network == "subway":
                track = event.Extensions[feeds.EXT["NyctStop"]].actual_track
            elif network in {"mnr", "lirr"}:
                track = event.Extensions[feeds.EXT["RailStop"]].track
            result["arrivals"].append(
                {
                    **info,
                    **times,
                    "stop_id": event.stop_id,
                    "track": track or None,
                    "direction": {1: "N", 2: "E", 3: "S", 4: "W"}.get(nyct.direction),
                }
            )


def _active(alert: Message, now: float) -> tuple[int, int] | None:
    if not alert.active_period:
        return 0, 0
    for period in alert.active_period:
        if period.start <= now and (not period.HasField("end") or now < period.end):
            return period.start, period.end
    return None


def _alerts(payload: Message, now: float, catalog: Catalog, lines: set[Line], result: dict) -> None:
    station = result["station"]
    networks = {network for network, _ in lines}
    for entity in payload.entity:
        if not entity.HasField("alert") or not (period := _active(entity.alert, now)):
            continue
        alert = entity.alert
        extension = alert.Extensions[feeds.EXT["MercuryAlert"]]
        matched = False
        routes, stations = set(), set()
        for item in alert.informed_entity:
            # GTFS selectors are ORed; fields within a selector are ANDed.
            # No cross-agency interpretation of numeric route/stop identifiers.
            network = AGENCIES.get(item.agency_id)
            if network not in networks:
                continue
            line = catalog.line(network, item.route_id or item.trip.route_id)
            uid = catalog.station(network, item.stop_id)
            if line in catalog.labels:
                routes.add(catalog.labels[line])
            if uid:
                stations.add(uid)
            if line[1] and line not in lines:
                continue
            if item.stop_id and (not uid or (station and uid != station)):
                continue
            if not station and uid and not line[1] and not catalog.serving[uid].intersection(lines):
                continue
            if not line[1] and not uid and (item.HasField("trip") or item.HasField("route_type")):
                continue
            matched = True
        if not matched:
            continue
        for item in extension.affected_stations:
            network = AGENCIES.get(item.agency_id)
            if network in networks and (uid := catalog.station(network, item.stop_id)):
                stations.add(uid)
        translations = alert.header_text.translation
        title = next((t.text for t in translations if t.language.split("-")[0] == "en"), None)
        # Untrusted source strings are for plain-text display only. Never turn
        # publisher links, markup or instructions into actions or model input.
        result["alerts"].append(
            {
                "feed": "alerts",
                "id": entity.id,
                "title": title or (translations[0].text if translations else ""),
                "routes": sorted(routes),
                "stations": sorted(stations),
                "effect": gtfs.Alert.Effect.Name(alert.effect),
                "category": extension.alert_type or None,
                "start": feeds.iso(period[0]),
                "end": feeds.iso(period[1]),
            }
        )


def _outages(
    equipment: list[dict],
    incidents: list[dict],
    station: str,
    now: float,
    catalog: Catalog,
) -> list[dict]:
    # An outage can affect several stations in a complex. Require an explicit
    # equipment ID and a published station ID, never station-name similarity.
    ids = {
        row["equipmentno"]
        for row in equipment
        if row["isactive"] == "Y"
        and any(
            catalog.station("subway", code) == station
            for code in re.split(r"[,/\s]+", row["elevatorsgtfsstopid"])
        )
    }
    results = []
    for row in incidents:
        if row["equipment"] not in ids or row["isupcomingoutage"] != "N":
            continue
        try:
            start = datetime.strptime(row["outagedate"], "%m/%d/%Y %I:%M:%S %p")
        except ValueError:
            continue
        if start > datetime.fromtimestamp(now, NY).replace(tzinfo=None):
            continue
        results.append(
            {
                "equipment": row["equipment"],
                "type": row["equipmenttype"],
                "location": row.get("serving") or "",
                "reason": row.get("reason") or "",
                "estimated_return": row.get("estimatedreturntoservice") or None,
            }
        )
    return results


def status() -> dict:
    """Passive diagnostics. No requests, even when the cache is empty."""
    now = time.time()
    return {
        "feeds": [
            feeds.report(key, slot.snapshot, slot.expires > time.monotonic(), now)
            for key, slot in feeds.CACHE.items()
        ]
    }


def live(station: str | None = None, route: str | None = None, refresh: bool = False) -> dict:
    catalog = _catalog(transit_store.active())
    lines = catalog.select(station, route)
    reports = feeds.retrieve(_sources(lines, station), refresh)
    now = time.time()
    result = {
        "station": station,
        "route": route,
        "checked_at": feeds.iso(now),
        "feeds": [],
        "arrivals": [],
        "alerts": [],
        "cancellations": [],
        "outages": [],
    }
    for key, (snapshot, cached) in reports.items():
        result["feeds"].append(feeds.report(key, snapshot, cached, now))
        if snapshot.freshness(now) != "current":
            continue
        if key == "alerts":
            _alerts(snapshot.payload, now, catalog, lines, result)
        else:
            _trips(key, snapshot.payload, now, catalog, lines, result)
    result["arrivals"].sort(key=lambda row: row["arrival"] or row["departure"])
    if station and "equipment" in reports and "outages" in reports:
        inventory, outages = reports["equipment"][0], reports["outages"][0]
        if inventory.payload and outages.payload and 0 <= now - outages.received <= 60:
            result["outages"] = _outages(inventory.payload, outages.payload, station, now, catalog)
    return result
