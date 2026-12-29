"""Allow-listed MTA adapters and process-local, on-demand single-flight cache.

A snapshot is never written to disk. Only the current response per source can be
used. A failed refresh replaces (rather than silently serving) a previous success.
"""

import json
import os
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime
from http.client import HTTPException, HTTPSConnection
from threading import Lock
from urllib.parse import urlencode

from google.protobuf import descriptor_pb2, descriptor_pool, message_factory
from google.protobuf.message import DecodeError, Message
from google.protobuf.unknown_fields import UnknownFieldSet
from google.transit import gtfs_realtime_pb2 as gtfs


# Wire field numbers from MTA-linked gtfs-realtime-{NYCT,MTARR,service-status}.proto.
# Private descriptors avoid registering extensions in unrelated protobuf consumers.
# Only fields actually used for presentation are decoded; never infer actual track
# from scheduled track, or a cancellation from absence in the NYCT replacement set.
def _extensions() -> tuple[type[Message], dict]:
    pool = descriptor_pool.DescriptorPool()
    pool.AddSerializedFile(gtfs.DESCRIPTOR.serialized_pb)
    file = descriptor_pb2.FileDescriptorProto(
        name="mta-live.proto",
        package="cityquery",
        dependency=[gtfs.DESCRIPTOR.name],
        syntax="proto2",
    )
    field_type = descriptor_pb2.FieldDescriptorProto
    strings, direction = field_type.TYPE_STRING, field_type.TYPE_INT32
    definitions = {
        "NyctTrip": (
            "TripDescriptor",
            1001,
            [(2, "is_assigned", field_type.TYPE_BOOL), (3, "direction", direction)],
        ),
        "NyctStop": ("TripUpdate.StopTimeUpdate", 1001, [(2, "actual_track", strings)]),
        "RailStop": ("TripUpdate.StopTimeUpdate", 1005, [(1, "track", strings)]),
        "MercuryAlert": ("Alert", 1001, [(3, "alert_type", strings)]),
    }
    for name, (target, number, fields) in definitions.items():
        message = file.message_type.add(name=name)
        for tag, label, kind in fields:
            message.field.add(name=label, number=tag, type=kind, label=field_type.LABEL_OPTIONAL)
        if name == "MercuryAlert":
            message.field.add(
                name="affected_stations",
                number=10,
                type=field_type.TYPE_MESSAGE,
                type_name=".transit_realtime.EntitySelector",
                label=field_type.LABEL_REPEATED,
            )
        file.extension.add(
            name=name.lower(),
            number=number,
            type=field_type.TYPE_MESSAGE,
            type_name=f".cityquery.{name}",
            extendee=f".transit_realtime.{target}",
            label=field_type.LABEL_OPTIONAL,
        )
    pool.Add(file)
    return message_factory.GetMessageClass(
        pool.FindMessageTypeByName("transit_realtime.FeedMessage")
    ), {name: pool.FindExtensionByName(f"cityquery.{name.lower()}") for name in definitions}


FeedMessage, EXT = _extensions()
BUS_KEY = "CITYQUERY_MTA_BUS_TIME_KEY"
MTA_HOST = "api-endpoint.mta.info"
BASE = "/Dataservice/mtagtfsfeeds/"
SUBWAY = {
    "1234567": "1 2 3 4 5 6 6X 7 7X GS",
    "ace": "A C E H",
    "bdfm": "B D F FX M FS",
    "g": "G",
    "jz": "J Z",
    "l": "L",
    "nqrw": "N Q R W",
    "si": "SI",
}


@dataclass(frozen=True)
class Source:
    name: str
    network: str
    kind: str
    path: str
    ttl: int = 20

    @property
    def needs_key(self) -> bool:
        return self.network == "bus" and self.kind == "trips"


SOURCES = {
    **{
        group: Source(
            f"NYCT · {routes}",
            "subway",
            "trips",
            "nyct%2Fgtfs" + ("" if group == "1234567" else f"-{group}"),
        )
        for group, routes in SUBWAY.items()
    },
    "lirr": Source("LIRR", "lirr", "trips", "lirr%2Fgtfs-lirr"),
    "mnr": Source("Metro-North", "mnr", "trips", "mnr%2Fgtfs-mnr"),
    "bus": Source("MTA Bus Time", "bus", "trips", "/tripUpdates", 30),
    "alerts": Source("MTA", "all", "alerts", "camsys%2Fall-alerts", 30),
    "outages": Source("NYCT · E&E", "subway", "outages", "nyct%2Fnyct_ene.json", 45),
    "equipment": Source(
        "NYCT · E&E", "subway", "equipment", "nyct%2Fnyct_ene_equipments.json", 3600
    ),
}


def parse(source: Source, raw: bytes) -> tuple[int | None, Message | list[dict]]:
    if source.kind in {"equipment", "outages"}:
        rows = json.loads(raw)
        required = (
            {"equipmentno", "elevatorsgtfsstopid", "isactive"}
            if source.kind == "equipment"
            else {"equipment", "outagedate", "isupcomingoutage", "equipmenttype"}
        )
        if not isinstance(rows, list) or (not rows and source.kind == "equipment"):
            raise ValueError("Invalid E&E data")
        optional = {"reason", "serving", "estimatedreturntoservice"}
        for row in rows:
            if (
                not isinstance(row, dict)
                or any(not isinstance(row.get(k), str) for k in required)
                or any(row.get(k) is not None and not isinstance(row[k], str) for k in optional)
            ):
                raise ValueError("Unexpected E&E schema")
        return None, rows  # No publication timestamp in the official E&E JSON.
    data = FeedMessage.FromString(raw)
    if (
        not data.IsInitialized()
        or data.header.gtfs_realtime_version not in {"1", "1.0", "2.0"}
        or data.header.incrementality != gtfs.FeedHeader.FULL_DATASET
        or any(f.field_number == 2 for f in UnknownFieldSet(data.header))
        or not 0 < data.header.timestamp < 253402300800
        or any(e.is_deleted for e in data.entity)
    ):
        raise ValueError("Unexpected GTFS-RT snapshot")
    if data.entity and not any(
        e.HasField("trip_update" if source.kind == "trips" else "alert") for e in data.entity
    ):
        raise ValueError("Unexpected GTFS-RT entity type")
    return data.header.timestamp, data


def _retry_delay(value: str | None) -> float:
    try:
        if value and value.isdigit():
            return max(30, float(value))
        if value:
            return max(30, parsedate_to_datetime(value).timestamp() - time.time())
    except (TypeError, ValueError, OverflowError):
        pass
    return 60


class RateLimit(Exception):
    pass


def _download(source: Source) -> bytes:
    # No redirects or user-controlled host/path, no client URL logging (Bus Time
    # uses query-string credentials). Never put upstream errors into API responses.
    host, path = MTA_HOST, BASE + source.path
    if source.needs_key:
        host = "gtfsrt.prod.obanyc.com"
        path = source.path + "?" + urlencode({"key": os.environ[BUS_KEY]})
    connection = HTTPSConnection(host, timeout=5)
    deadline = time.monotonic() + 10
    limit = (48 if source.needs_key else 8) * 1024**2
    try:
        connection.request("GET", path, headers={"User-Agent": "CityQuery/3B local research"})
        with connection.getresponse() as response:
            if response.status == 429 or (
                response.status == 503 and response.getheader("Retry-After")
            ):
                raise RateLimit(_retry_delay(response.getheader("Retry-After")))
            if response.status != 200:
                raise OSError("Provider unavailable")
            body = bytearray()
            while chunk := response.read1(65536):
                if len(body) + len(chunk) > limit or time.monotonic() > deadline:
                    raise OSError("Response outside expected bounds")
                body.extend(chunk)
            if response.length:
                raise OSError("Incomplete response")
            return bytes(body)
    finally:
        connection.close()


def iso(epoch: float | None) -> str | None:
    if epoch is None or not 0 < epoch < 253402300800:
        return None
    return datetime.fromtimestamp(epoch, UTC).isoformat()


@dataclass(frozen=True)
class Snapshot:
    state: str = "unchecked"
    received: float | None = None
    timestamp: int | None = None
    latency_ms: float | None = None
    size: int = 0
    payload: Message | list[dict] | None = None

    def freshness(self, now: float) -> str:
        if self.timestamp is None:
            return self.state
        if now - self.timestamp > 60 or self.timestamp - now > 5:
            return "stale"
        return "current"


@dataclass
class Slot:
    snapshot: Snapshot = Snapshot()
    requests: int = 0
    hits: int = 0
    expires: float = 0
    retry: float = 0
    lock: Lock = field(default_factory=Lock)

    def get(self, source: Source, refresh: bool) -> tuple[Snapshot, bool]:
        with self.lock:
            if source.needs_key and not os.getenv(BUS_KEY):
                return Snapshot("key_required"), False
            started = time.monotonic()
            if started < self.retry or (not refresh and started < self.expires):
                self.hits += 1
                return self.snapshot, True
            self.requests += 1
            size = 0
            delay = 30
            payload = timestamp = None
            try:
                raw = _download(source)
                size = len(raw)
                timestamp, payload = parse(source, raw)
                state = "untimed" if timestamp is None else "current"
                delay = 3600 if source.kind == "equipment" else 10
            except RateLimit as exc:
                state, delay = "rate_limited", exc.args[0]
            except (HTTPException, OSError):
                state = "unavailable"
            except (ValueError, DecodeError, RecursionError):
                state = "invalid"
            finished = time.monotonic()
            self.retry = finished + delay
            self.expires = finished + source.ttl if payload is not None else self.retry
            self.snapshot = Snapshot(
                state, time.time(), timestamp, round((finished - started) * 1000, 2), size, payload
            )
            return self.snapshot, False


CACHE = {key: Slot() for key in SOURCES}
_POOL = ThreadPoolExecutor(max_workers=4, thread_name_prefix="mta-live")


def retrieve(keys: set[str], refresh: bool = False) -> dict[str, tuple[Snapshot, bool]]:
    pending = {key: _POOL.submit(CACHE[key].get, SOURCES[key], refresh) for key in sorted(keys)}
    return {key: task.result() for key, task in pending.items()}


def report(key: str, snapshot: Snapshot, cached: bool, now: float) -> dict:
    source, slot = SOURCES[key], CACHE[key]
    state = snapshot.freshness(now)
    if source.needs_key and not os.getenv(BUS_KEY):
        state = "key_required"
    return {
        "id": key,
        "name": source.name,
        "kind": source.kind,
        "state": state,
        "feed_time": iso(snapshot.timestamp),
        "retrieved": iso(snapshot.received),
        "age_s": int(now - snapshot.timestamp) if snapshot.timestamp else None,
        "latency_ms": snapshot.latency_ms,
        "bytes": snapshot.size,
        "cache_hits": slot.hits,
        "requests": slot.requests,
        "cached": cached,
    }
