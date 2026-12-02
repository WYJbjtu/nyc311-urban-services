"""Phase A only: bounded NYC Open Data GETs; print aggregates, never raw rows."""

import json
import math
import re
import sys
from collections import Counter, defaultdict
from collections.abc import Iterable
from datetime import UTC, datetime, timedelta
from statistics import median
from typing import Any
from urllib.parse import urlencode
from urllib.request import urlopen
from zoneinfo import ZoneInfo

DATASET = "erm2-nwe9"
HOST = "https://data.cityofnewyork.us"
META = f"{HOST}/api/views/{DATASET}.json"
API = f"{HOST}/resource/{DATASET}.json"
STARTS = (
    "2020-02-12T08:00:00",
    "2020-08-22T18:00:00",
    "2021-03-14T01:00:00",
    "2021-11-07T00:00:00",
    "2022-05-18T12:00:00",
    "2023-01-09T04:00:00",
    "2023-09-23T16:00:00",
    "2024-07-04T20:00:00",
    "2025-10-17T10:00:00",
    "2026-11-15T00:00:00",
)
LIMIT = 500
REGION = ":@computed_region_yeji_bk3q"
DATES = ("created_date", "closed_date", "due_date", "resolution_action_updated_date")
type Row = dict[str, Any]


def parameters(start: str, computed: list[str]) -> dict[str, str]:
    end = (datetime.fromisoformat(start) + timedelta(days=1)).isoformat()
    return {
        "$select": ", ".join(["*", *(f"`{field}`" for field in computed)]),
        "$where": f"created_date >= '{start}' AND created_date < '{end}'",
        "$order": "created_date ASC, unique_key ASC",
        "$limit": str(LIMIT),
    }


def fetch(url: str) -> Any:
    cap = 8 * 1024 * 1024
    with urlopen(url, timeout=60) as response:
        payload = response.read(cap + 1)
    if len(payload) > cap:
        raise ValueError("Response exceeded byte cap")
    return json.loads(payload)


def missing(value: Any) -> bool:
    return value is None or (isinstance(value, str) and not value.strip())


def encoded(value: Any) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"))


def dependency(rows: list[Row], left: str, right: str) -> Row:
    """Count determinants with multiple observed dependents; skip incomplete pairs."""
    pairs: dict[str, set[str]] = defaultdict(set)
    for row in rows:
        if not missing(row.get(left)) and not missing(row.get(right)):
            pairs[row[left]].add(row[right])
    multi = sorted(k for k, values in pairs.items() if len(values) > 1)
    return {
        "determinants": len(pairs),
        "distinct_pairs": sum(map(len, pairs.values())),
        "multi_valued": len(multi),
        "examples_truncated": {k: sorted(pairs[k])[:4] for k in multi[:4]},
    }


def number(value: Any) -> float | None:
    # float() coerces JSON booleans to 0.0/1.0, which are plausible coordinate values.
    if isinstance(value, bool):
        return None
    try:
        v = float(value)
        return v if math.isfinite(v) else None
    except (ValueError, TypeError, OverflowError):
        return None


def spatial(rows: list[Row]) -> Row:
    counts: Counter[str] = Counter()
    xs, ys = [], []
    regions: dict[str, Counter[str]] = defaultdict(Counter)
    for r in rows:
        lon, lat = r.get("longitude"), r.get("latitude")
        x, y = number(lon), number(lat)
        valid = x is not None and y is not None and -180 <= x <= 180 and -90 <= y <= 90
        if missing(lon) and missing(lat):
            counts["both_missing"] += 1
        elif missing(lon) or missing(lat):
            counts["one_missing"] += 1
        elif not valid:
            counts["invalid_complete_pair"] += 1
        elif x is not None and y is not None:
            xs.append(x)
            ys.append(y)
            counts["valid_pairs"] += 1
            counts["outside_rough_nyc_box"] += not (-74.3 <= x <= -73.65 and 40.45 <= y <= 40.95)
        loc = r.get("location")
        if not missing(loc):
            coords = loc.get("coordinates") if isinstance(loc, dict) else None
            if not (isinstance(coords, list) and len(coords) == 2 and loc.get("type") == "Point"):
                counts["malformed_location"] += 1
            else:
                px, py = map(number, coords)
                if px is None or py is None or not (-180 <= px <= 180 and -90 <= py <= 90):
                    counts["malformed_location"] += 1
                elif valid and x is not None and y is not None:
                    counts["comparable_points"] += 1
                    counts["point_disagrees_gt_1e-6_degrees"] += (
                        max(abs(x - px), abs(y - py)) > 1e-6
                    )
        if valid and not missing(r.get(REGION)) and not missing(r.get("borough")):
            regions[r[REGION]][r["borough"]] += 1
    return {
        "counts": counts,
        "longitude_range": [min(xs), max(xs)] if xs else None,
        "latitude_range": [min(ys), max(ys)] if ys else None,
        "borough_by_computed_region_valid_pairs": regions,
    }


def temporal(rows: list[Row]) -> Row:
    formats: dict[str, Counter[str]] = {k: Counter() for k in DATES}
    closed_by_status: dict[str, Counter[str]] = defaultdict(Counter)
    durations = []
    ny = ZoneInfo("America/New_York")  # Hypothesis for a DST diagnostic, not a conversion rule.
    for row in rows:
        local = {}
        for k in DATES:
            value = row.get(k)
            if missing(value):
                continue
            try:
                dt = datetime.fromisoformat(value)
            except (ValueError, TypeError):
                formats[k]["unparseable"] += 1
                continue
            if dt.tzinfo is not None:
                formats[k]["offset_present"] += 1
                continue
            local[k] = dt
            formats[k]["naive"] += 1
            if re.fullmatch(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d\.\d{3}", value):
                formats[k]["iso_milliseconds_no_offset"] += 1
            first, second = (dt.replace(tzinfo=ny, fold=i).utcoffset() for i in (0, 1))
            if first != second and first is not None and second is not None:
                formats[k]["possible_gap" if second > first else "possible_fold"] += 1
        status = "(missing)" if missing(row.get("status")) else row["status"]
        closed_by_status[status][
            "missing_close" if missing(row.get("closed_date")) else "dated"
        ] += 1
        if "closed_date" in local and "created_date" in local:
            durations.append((local["closed_date"] - local["created_date"]).total_seconds() / 3600)
    return {
        "formats": formats,
        "close_presence_by_status": closed_by_status,
        "naive_pairs": len(durations),
        "negative": sum(d < 0 for d in durations),
        "zero": durations.count(0),
        "over_365_days": sum(d > 365 * 24 for d in durations),
        "min_median_max_hours_all_pairs": (
            [round(v, 3) for v in (min(durations), median(durations), max(durations))]
            if durations
            else None
        ),
    }


def summarize(rows: list[Row], fields: Iterable[str]) -> Row:
    fields = list(fields)
    ids = [r["unique_key"] for r in rows if not missing(r.get("unique_key"))]
    columns = {}
    for k in fields:
        present = [encoded(r[k]) for r in rows if not missing(r.get(k))]
        n = len(rows) - len(present)
        columns[k] = {
            "missing": n,
            "missing_pct": round(100 * n / len(rows), 2) if rows else None,
            "distinct_present": len(set(present)),
        }
    return {
        "rows": len(rows),
        "columns": columns,
        "unexpected_fields": sorted({k for r in rows for k in r} - set(fields)),
        "duplicate_excess_full_rows": len(rows) - len({encoded(row) for row in rows}),
        "duplicate_excess_nonblank_keys": len(ids) - len(set(ids)),
        "non_decimal_ids": sum(re.fullmatch(r"[0-9]+", str(v)) is None for v in ids),
        "present_zip_not_five_digits": sum(
            re.fullmatch(r"[0-9]{5}", str(r["incident_zip"])) is None
            for r in rows
            if not missing(r.get("incident_zip"))
        ),
        "frequencies": {
            k: Counter(r[k] for r in rows if not missing(r.get(k)))
            for k in ("agency", "status", "borough", "open_data_channel_type")
        },
        "top_categories": Counter(
            r["complaint_type"] for r in rows if not missing(r.get("complaint_type"))
        ).most_common(10),
        "dependencies": {
            f"{a} -> {b}": dependency(rows, a, b)
            for a, b in (
                ("agency", "agency_name"),
                ("agency_name", "agency"),
                ("complaint_type", "descriptor"),
                ("descriptor", "complaint_type"),
                ("complaint_type", "agency"),
                ("incident_zip", "borough"),
                ("borough", "incident_zip"),
            )
        },
        "temporal": temporal(rows),
        "spatial": spatial(rows),
    }


def profile() -> Row:
    retrieved = datetime.now(UTC).isoformat(timespec="seconds")
    metadata = fetch(META)
    if not isinstance(metadata, dict) or metadata.get("id") != DATASET:
        raise ValueError("Unexpected dataset metadata or ID")
    columns = metadata.get("columns")
    if not isinstance(columns, list) or not columns:
        raise ValueError("Missing column inventory in dataset metadata")
    fields: list[str] = []
    for column in columns:
        field = column.get("fieldName") if isinstance(column, dict) else None
        if not isinstance(field, str) or not field.strip():
            raise ValueError("Invalid column name in dataset metadata")
        fields.append(field)
    computed = [k for k in fields if k.startswith(":@computed_region_")]
    rows, windows = [], []
    for start in STARTS:
        url = API + "?" + urlencode(parameters(start, computed))
        page = fetch(url)
        if (
            not isinstance(page, list)
            or len(page) > LIMIT
            or not all(isinstance(r, dict) for r in page)
        ):
            raise ValueError(f"Unexpected response for {start}")
        rows.extend(page)
        windows.append({"url": url, "returned": len(page)})
    return {
        "dataset": DATASET,
        "retrieval_started_utc": retrieved,
        "metadata_url": META,
        "rows_updated_utc": datetime.fromtimestamp(metadata["rowsUpdatedAt"], UTC).isoformat(),
        "view_modified_utc": datetime.fromtimestamp(metadata["viewLastModified"], UTC).isoformat(),
        "windows": windows,
        **summarize(rows, fields),
    }


if __name__ == "__main__":
    try:
        result = profile()
    except (OSError, ValueError, KeyError) as exc:
        sys.exit(f"Profile incomplete ({type(exc).__name__}): {exc}")
    print(json.dumps(result, indent=2, sort_keys=True))
