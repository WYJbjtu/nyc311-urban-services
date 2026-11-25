"""Validate all retained fields before treating a null as an observation."""

import re
from datetime import datetime

from etl.fetch_nyc311 import FIELDS
from etl.transforms import WALL, is_nyc_bbox, is_world_coordinate

TEXT = {
    "agency": "agency_code",
    "agency_name": "reported_agency_name",
    "complaint_type": "category_label",
    "descriptor": "category_detail",
    "status": "status",
    "borough": "administrative_area",
    "community_board": "community_board",
    "incident_zip": "postal_code",
    "open_data_channel_type": "submission_channel",
}
DATES = {
    "created_date": "created_at",
    "closed_date": "closed_at",
    "resolution_action_updated_date": "resolution_action_updated_at",
}
NUMBER = r"[+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:[Ee][+-]?\d+)?"


class Invalid(ValueError):
    """Message is a field/reason code, never its sensitive value."""


def mapped(row: dict) -> dict:
    if row.keys() != set(FIELDS):
        raise Invalid("partial_projection")
    if any(not isinstance(v, str) or "\x00" in v for v in row.values()):
        raise Invalid("field_type")
    key = row["unique_key"]
    if not key or key != key.strip():
        raise Invalid("unique_key")
    r = {dest: row[src] if row[src].strip() else None for src, dest in TEXT.items()}
    r["external_request_id"] = key
    for src, dest in {**DATES, "portal_updated_at": "source_row_updated_at"}.items():
        value = row[src]
        r[dest] = None
        if value.strip():
            pattern = WALL + (
                r"(?:Z|[+-](?:[01]\d|2[0-3]):[0-5]\d)" if src == "portal_updated_at" else ""
            )
            try:
                if not re.fullmatch(pattern, value):
                    raise ValueError
                r[dest] = datetime.fromisoformat(value)
            except ValueError:
                raise Invalid(src) from None
    lon, lat, loc = (row[k].strip() for k in ("longitude", "latitude", "location"))
    r.update(lon=None, lat=None, outside_bbox=False)
    if lon or lat or loc:
        point = re.fullmatch(rf"POINT\s*\(\s*({NUMBER})\s+({NUMBER})\s*\)", loc, re.I)
        if not re.fullmatch(NUMBER, lon) or not re.fullmatch(NUMBER, lat):
            raise Invalid("coordinate_pair")
        x, y = float(lon), float(lat)
        if not point or not is_world_coordinate(x, y) or (x, y) == (0, 0):
            raise Invalid("coordinate_pair")
        a, b = map(float, point.groups())
        if not is_world_coordinate(a, b) or abs(x - a) > 1e-6 or abs(y - b) > 1e-6:
            raise Invalid("point_disagreement")
        r.update(lon=x, lat=y, outside_bbox=not is_nyc_bbox(x, y))
    return r
