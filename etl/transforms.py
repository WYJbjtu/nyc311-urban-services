"""Pure parsing helpers shared by the loader and its unit tests.

The SQL staging layer mirrors these rules; keeping a small Python implementation
lets the repository test the contract without a live database.
"""

from __future__ import annotations

from datetime import datetime

WORLD_LON = (-180.0, 180.0)
WORLD_LAT = (-90.0, 90.0)
NYC_LON = (-74.30, -73.60)
NYC_LAT = (40.40, 41.00)


def normalise_text(value: str | None) -> str | None:
    """Trim surrounding whitespace and turn an empty result into ``None``."""
    if value is None:
        return None
    cleaned = value.strip()
    return cleaned or None


def parse_timestamp(value: str | None) -> datetime | None:
    """Parse an ISO-like source timestamp; malformed input becomes ``None``."""
    cleaned = normalise_text(value)
    if cleaned is None:
        return None
    try:
        return datetime.fromisoformat(cleaned.replace("T", " "))
    except ValueError:
        return None


def parse_float(value: str | None) -> float | None:
    """Parse a numeric source value; malformed input becomes ``None``."""
    cleaned = normalise_text(value)
    if cleaned is None:
        return None
    try:
        return float(cleaned)
    except ValueError:
        return None


def is_world_coordinate(lon: float | None, lat: float | None) -> bool:
    """Return True for a finite lon/lat pair inside the WGS84 bounds."""
    if lon is None or lat is None:
        return False
    return WORLD_LON[0] <= lon <= WORLD_LON[1] and WORLD_LAT[0] <= lat <= WORLD_LAT[1]


def is_nyc_bbox(lon: float | None, lat: float | None) -> bool:
    """Return True when a valid pair also falls inside the NYC QA bounding box."""
    if not is_world_coordinate(lon, lat):
        return False
    assert lon is not None and lat is not None
    return NYC_LON[0] <= lon <= NYC_LON[1] and NYC_LAT[0] <= lat <= NYC_LAT[1]


def is_five_digit_zip(value: str | None) -> bool:
    """Return True only for a five-digit postal code kept as text."""
    cleaned = normalise_text(value)
    return bool(cleaned and len(cleaned) == 5 and cleaned.isdigit())
