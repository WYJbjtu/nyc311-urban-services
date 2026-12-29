"""On-demand MTA subway O-D estimates. One directional pair/month, no journey inference."""

import json
import math
import re
import time
from collections import OrderedDict
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime
from pathlib import Path
from threading import Lock

import httpx

from backend.app.services import transit_geo, transit_store
from backend.app.services.transit_dates import NY

DAYS = ("Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday")
CELLS = len(DAYS) * 24
_FIELDS = (
    "year,month,day_of_week,hour_of_day,origin_station_complex_id,destination_station_complex_id,"
    "origin_station_complex_name,destination_station_complex_name,estimated_average_ridership"
)
_TTL = 900  # seconds, including empty results. No persistent storage.
_cache: OrderedDict[tuple[str, str, str, str], tuple[float, dict]] = OrderedDict()
_lock = Lock()
_retry_at = 0.0


class InvalidSelection(ValueError):
    """Only published subway parents in two distinct official complexes are eligible."""


class Throttled(Exception):
    """Do not reissue requests during the provider's backoff interval."""


def _complex(root: Path, station: str) -> str:
    groups = transit_geo._complexes(root)
    # The static station table also contains SIR. Never infer an ID from a nearby
    # platform, a similar name or a route code, even for an unambiguous place.
    code = groups.get(station, "")
    public = transit_geo._catalog(root).stops.get(station)
    if not re.fullmatch("[0-9]+", code) or not public or public["mode"] != "subway":
        raise InvalidSelection("unmatched_subway_station")
    return code


def _parse(data: object, filters: dict[str, str]) -> dict:
    if not isinstance(data, list) or len(data) > CELLS:
        raise ValueError("Unexpected O-D cardinality")
    rows = {}
    names: dict[str, str] = {}
    for record in data:
        if not isinstance(record, dict) or any(record.get(k) != v for k, v in filters.items()):
            raise ValueError("Unexpected O-D source identifiers")
        for side in ("origin", "destination"):
            name = record[side + "_station_complex_name"]
            if (
                not isinstance(name, str)
                or not name.strip()
                or names.setdefault(side, name) != name
            ):
                raise ValueError("Inconsistent O-D station label")
        day = DAYS.index(record["day_of_week"])
        hour = int(record["hour_of_day"])
        value = float(record["estimated_average_ridership"])
        if not (
            str(hour) == record["hour_of_day"]
            and 0 <= hour < 24
            and (day, hour) not in rows
            and math.isfinite(value)
            and value >= 0
            and not isinstance(record["estimated_average_ridership"], bool)
        ):
            raise ValueError("Invalid or duplicate O-D observation")
        rows[day, hour] = value
    # A missing combination is not a zero. The source timestamp is a representative
    # week, not a service date. Keep the actual source grain instead of summing means.
    return {
        "names": names,
        "rows": [{"day": DAYS[d], "hour": h, "average": rows[d, h]} for d, h in sorted(rows)],
    }


def _delay(header: str) -> float:
    if header.isdecimal() and len(header) <= 10:
        return max(1, int(header))
    try:
        return max(1, (parsedate_to_datetime(header) - datetime.now(UTC)).total_seconds())
    except (ValueError, TypeError, OverflowError):
        return 60


def _fetch(month: str, origin: str, destination: str) -> dict:
    global _retry_at
    year, number = month.split("-")
    source = "y2qv-fytt" if year == "2025" else "28vm-gjqr"
    filters = {
        "year": year,
        "month": str(int(number)),
        "origin_station_complex_id": origin,
        "destination_station_complex_id": destination,
    }
    start = time.monotonic()
    with httpx.stream(
        "GET",
        f"https://data.ny.gov/resource/{source}.json",
        # Request one extra row so an unexpected dimension cannot silently truncate a profile.
        params={**filters, "$select": _FIELDS, "$limit": CELLS + 1},
        trust_env=False,
        timeout=httpx.Timeout(45, connect=5),
        follow_redirects=False,
    ) as response:
        if response.status_code == 429:
            _retry_at = time.monotonic() + _delay(response.headers.get("retry-after", ""))
            raise Throttled
        response.raise_for_status()
        if "application/json" not in response.headers.get("content-type", ""):
            raise ValueError("Not an O-D dataset")
        body = bytearray()
        for part in response.iter_bytes(8192):
            if len(body) + len(part) > 256 * 1024 or time.monotonic() - start > 50:
                raise ValueError("O-D response exceeded expected bounds")
            body.extend(part)
        data = _parse(json.loads(body), filters)
        return {
            **data,
            "source": source,
            "month": month,
            "origin": origin,
            "destination": destination,
            "retrieved": datetime.now(UTC).isoformat(),
            "modified": response.headers.get("last-modified"),
            "etag": response.headers.get("etag"),
            "bytes": response.num_bytes_downloaded,
            "latency_ms": round((time.monotonic() - start) * 1000, 1),
        }


def flows(month: str, origin: str, destination: str) -> dict:
    current = datetime.now(NY).strftime("%Y-%m")
    if not re.fullmatch("[0-9]{4}-(0[1-9]|1[0-2])", month) or not "2025-01" <= month < current:
        raise InvalidSelection("choose_completed_month")
    root = transit_store.active()
    a, b = _complex(root, origin), _complex(root, destination)
    if a == b:
        raise InvalidSelection("same_station_complex")
    key = root.name, month, a, b
    # Serialize these slow, infrequent queries only. Alias requests for the same
    # physical pair reuse the validated result; reverse direction has its own key.
    if not _lock.acquire(timeout=50):
        raise Throttled
    try:
        now = time.monotonic()
        if key in _cache and _cache[key][0] > now:
            _cache.move_to_end(key)
            return {**_cache[key][1], "cached": True}
        if _retry_at > now:
            raise Throttled
        result = {**_fetch(month, a, b), "static_edition": root.name}
        _cache[key] = (time.monotonic() + _TTL, result)
        _cache.move_to_end(key)
        if len(_cache) > 64:
            _cache.popitem(last=False)
        return {**result, "cached": False}
    finally:
        _lock.release()
