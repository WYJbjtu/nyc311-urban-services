"""Execute Member 3's named psycopg contracts without translating their SQL."""

from datetime import datetime
from typing import Any

from sqlalchemy import Connection, RowMapping

from backend.app.schemas.geography import BY_REPORT
from backend.app.schemas.query import CategoryWindow, Lookup, Search, Window
from backend.app.services import cursors
from backend.app.services.atlas import values
from backend.app.services.cohorts import predicate
from benchmarks.query_contracts import contracts_by_name

CONTRACTS = contracts_by_name()
REPORT_LIMIT = 500


def contract_rows(
    conn: Connection, name: str, params: dict[str, Any], *, report: bool = False
) -> list[RowMapping]:
    contract = CONTRACTS[name]
    # Representative benchmark inputs are NOT application defaults.
    if params.keys() != contract.parameters.keys():
        raise RuntimeError("Shared query interface changed; review API bindings")
    sql = contract.sql
    if report:
        sql += " LIMIT %(_row_budget)s"
        params = {**params, "_row_budget": REPORT_LIMIT + 1}
    return list(conn.exec_driver_sql(sql, params).mappings())


def search(
    conn: Connection, query: Search, anchor: tuple[datetime | None, int | None]
) -> dict[str, Any]:
    params = values(query)
    params.update(last_time=anchor[0], last_id=anchor[1], limit=query.limit + 1)
    after = " AND (r.created_at,r.request_id)<(%(last_time)s,%(last_id)s)" if anchor[0] else ""
    sql = (
        RECORD_SQL
        + " WHERE "
        + predicate(params)
        + after
        + " ORDER BY r.created_at DESC,r.request_id DESC LIMIT %(limit)s"
    )
    rows = [public_record(row) for row in conn.exec_driver_sql(sql, params).mappings()]
    cursor = None
    if len(rows) > query.limit:
        rows.pop()  # Resume after the last DELIVERED row, not the lookahead row.
        cursor = cursors.encode(rows[-1]["created_at"], rows[-1]["request_id"], query)
    return {"items": rows, "next_cursor": cursor}


def radius_first_page(
    conn: Connection, window: Window, longitude: float, latitude: float, metres: float
) -> list[RowMapping]:
    """Internal only, for approved synthetic tests; no public handler or continuation."""
    if not (-180 <= longitude <= 180 and -90 <= latitude <= 90 and 0 < metres <= 5000):
        raise ValueError("Invalid point or radius")
    return contract_rows(
        conn,
        "q5_radius_search",
        dict(
            **window.model_dump(include={"start", "end"}),
            longitude=longitude,
            latitude=latitude,
            radius_metres=metres,
            last_distance=None,
            last_id=None,
            limit=100,
        ),
    )


def analytics(conn: Connection, name: str, window: Window) -> dict[str, Any]:
    rows = contract_rows(conn, name, window.model_dump(), report=True)
    return {"items": rows[:REPORT_LIMIT], "truncated": len(rows) > REPORT_LIMIT}


def monthly(conn: Connection, window: CategoryWindow) -> dict[str, Any]:
    report = analytics(conn, "q6_monthly_volume", window)
    report["items"] = [
        {
            **row,
            "partial_window": row["month"] < window.start
            or (row["month"].year, row["month"].month) == (window.end.year, window.end.month),
        }
        for row in report["items"]
    ]
    return report


def dataset_sql(months: int = 0) -> str:
    # Only fixed expressions are repeated; every receipt boundary is a bound timestamp.
    extra = ""
    if months:
        bucket = "count(*) FILTER (WHERE created_at >= %s AND created_at < %s)"
        extra = ", ARRAY[" + ", ".join([bucket] * months) + "] AS month_counts"
    return f"""
SELECT source_key, dataset_url, stats.* FROM data_sources CROSS JOIN (
    SELECT count(*) AS accepted_count, min(created_at) AS min_created_at,
           max(created_at) AS max_created_at, max(source_observed_at) AS latest_observed_at,
           max(ingested_at) AS latest_ingested_at{extra} FROM service_requests
) AS stats
"""


DATASET_SQL = dataset_sql()

# Reviewed problem descriptors, not arbitrary reported free text. Null is not a redaction.
DESCRIPTORS = frozenset(
    (
        "Loud Music/Party|Blocked Hydrant|ENTIRE BUILDING|Posted Parking Sign Violation|"
        "Banging/Pounding|No Access|Blocked Sidewalk|APARTMENT ONLY|Loud Talking|N/A|Trash|"
        "With License Plate|PESTS|Partial Access|Derelict Vehicles|Commercial Overnight Parking|"
        "Pothole|Removal Request|MOLD|Blocked Crosswalk|Double Parked Blocking Traffic|WALL|"
        "Use Outside|CEILING|Street Light Out|FLOOR|Car/Truck Music|Controller|"
        "Parking Permit Improper Use|DOOR|Food Vendor|Other|Rat Sighting|WATER SUPPLY|"
        "Non-Chronic|Blocked Bike Lane|GARBAGE/RECYCLING STORAGE|Graffiti|SLOW LEAK|BATHTUB/SHOWER|"
        "Dirty Water (WE)|Compost|Broken Sidewalk|Car/Truck Horn|TOILET"
    ).split("|")
)


def public_record(row: RowMapping) -> dict:
    data = dict(row)
    desc = data.pop("category_detail")
    board = data.pop("community_board")
    data.update(
        problem_detail=desc if desc in DESCRIPTORS else None,
        detail_withheld=desc is not None and desc not in DESCRIPTORS,
        district=BY_REPORT.get((data["administrative_area"], board)),
    )
    return data


RECORD_SQL = """
SELECT r.request_id, r.external_request_id, r.agency_code, a.display_name AS agency_display_name,
       r.category_detail, r.community_board, c.category_label, r.status, r.created_at,
       r.closed_at, r.administrative_area,
       r.submission_channel, r.reported_agency_name, r.resolution_action_updated_at
FROM service_requests r LEFT JOIN categories c USING (category_id)
LEFT JOIN agencies a ON (a.source_id,a.agency_code) = (r.source_id,r.agency_code)
"""
DETAIL_SQL = RECORD_SQL + " WHERE r.request_id = %(id)s"

LOOKUPS = {
    "agencies": ("agency_code", "SELECT agency_code, display_name FROM agencies"),
    "categories": ("category_label", "SELECT category_label FROM categories"),
}


def lookup(conn: Connection, name: str, query: Lookup) -> dict[str, Any]:
    key, projection = LOOKUPS[name]  # Only server-owned identifiers, never user input.
    rows = list(
        conn.exec_driver_sql(
            projection + f" WHERE %(after)s::text IS NULL OR {key} > %(after)s "
            f"ORDER BY {key} LIMIT %(n)s",
            {"after": query.after, "n": query.limit + 1},
        ).mappings()
    )
    more = len(rows) > query.limit
    items = rows[: query.limit]
    return {"items": items, "next_after": items[-1][key] if more else None}
