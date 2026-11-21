"""The six reproducible application-query contracts owned by Member 3.

The SQL is deliberately read-only.  Parameters use psycopg's named style so the
same contracts can be used by the benchmark runner and by a future API layer.
"""

from dataclasses import dataclass
from typing import Any


@dataclass(frozen=True)
class QueryContract:
    """A query, its stable name, and a representative parameter set."""

    name: str
    description: str
    sql: str
    parameters: dict[str, Any]


COMMON_TIME = {
    "start": "2025-01-01 00:00:00",
    "end": "2025-02-01 00:00:00",
}


QUERY_CONTRACTS = (
    QueryContract(
        name="q1_request_search",
        description=(
            "Search requests in a half-open time interval with optional agency/category filters."
        ),
        sql="""
            SELECT r.request_id, r.external_request_id, r.agency_code,
                   c.category_label, r.status, r.created_at, r.closed_at,
                   r.administrative_area
            FROM service_requests AS r
            LEFT JOIN categories AS c ON c.category_id = r.category_id
            WHERE r.created_at >= %(start)s
              AND r.created_at < %(end)s
              AND (%(agency_code)s IS NULL OR r.agency_code = %(agency_code)s)
              AND (%(category_label)s IS NULL OR c.category_label = %(category_label)s)
              AND (%(status)s IS NULL OR r.status = %(status)s)
              AND (%(borough)s IS NULL OR r.administrative_area = %(borough)s)
            ORDER BY r.created_at DESC, r.request_id DESC
            LIMIT %(limit)s
        """,
        parameters={
            **COMMON_TIME,
            "agency_code": None,
            "category_label": None,
            "status": None,
            "borough": None,
            "limit": 100,
        },
    ),
    QueryContract(
        name="q2_agency_category_counts",
        description="Count requests by reported agency and exact category label.",
        sql="""
            SELECT r.agency_code, c.category_label, COUNT(*) AS request_count
            FROM service_requests AS r
            LEFT JOIN categories AS c ON c.category_id = r.category_id
            WHERE r.created_at >= %(start)s
              AND r.created_at < %(end)s
            GROUP BY r.agency_code, c.category_label
            ORDER BY request_count DESC, r.agency_code NULLS LAST,
                     c.category_label NULLS LAST
        """,
        parameters=COMMON_TIME.copy(),
    ),
    QueryContract(
        name="q3_median_close_time",
        description=(
            "Report eligible closed-request counts and median wall-clock hours by category."
        ),
        sql="""
            SELECT c.category_label,
                   COUNT(*) AS all_requests,
                   COUNT(*) FILTER (WHERE r.status = 'Closed') AS closed_requests,
                   COUNT(*) FILTER (
                       WHERE r.status = 'Closed'
                         AND r.created_at IS NOT NULL
                         AND r.closed_at IS NOT NULL
                         AND r.closed_at >= r.created_at
                   ) AS eligible_requests,
                   percentile_cont(0.5) WITHIN GROUP (
                       ORDER BY EXTRACT(EPOCH FROM (r.closed_at - r.created_at)) / 3600.0
                   ) FILTER (
                       WHERE r.status = 'Closed'
                         AND r.created_at IS NOT NULL
                         AND r.closed_at IS NOT NULL
                         AND r.closed_at >= r.created_at
                   ) AS median_close_hours
            FROM service_requests AS r
            LEFT JOIN categories AS c ON c.category_id = r.category_id
            WHERE r.created_at >= %(start)s
              AND r.created_at < %(end)s
            GROUP BY c.category_label
            ORDER BY median_close_hours DESC NULLS LAST, c.category_label NULLS LAST
        """,
        parameters=COMMON_TIME.copy(),
    ),
    QueryContract(
        name="q4_borough_counts",
        description="Compare reported request volumes across administrative areas.",
        sql="""
            SELECT r.administrative_area, COUNT(*) AS request_count
            FROM service_requests AS r
            WHERE r.created_at >= %(start)s
              AND r.created_at < %(end)s
            GROUP BY r.administrative_area
            ORDER BY request_count DESC, r.administrative_area NULLS LAST
        """,
        parameters=COMMON_TIME.copy(),
    ),
    QueryContract(
        name="q5_radius_search",
        description="Find geocoded requests within a radius in metres of a WGS84 point.",
        sql="""
            SELECT r.request_id, r.external_request_id, r.created_at,
                   r.agency_code, r.status,
                   ST_Distance(
                       r.position,
                       ST_SetSRID(ST_MakePoint(%(longitude)s, %(latitude)s), 4326)::geography
                   ) AS distance_metres
            FROM service_requests AS r
            WHERE r.position IS NOT NULL
              AND ST_DWithin(
                    r.position,
                    ST_SetSRID(ST_MakePoint(%(longitude)s, %(latitude)s), 4326)::geography,
                    %(radius_metres)s
                  )
            ORDER BY distance_metres ASC, r.request_id ASC
            LIMIT %(limit)s
        """,
        parameters={
            "longitude": -73.9857,
            "latitude": 40.7484,
            "radius_metres": 1000,
            "limit": 100,
        },
    ),
    QueryContract(
        name="q6_monthly_volume",
        description="Count incoming requests by source-calendar month.",
        sql="""
            SELECT DATE_TRUNC('month', r.created_at) AS month,
                   COUNT(*) AS request_count
            FROM service_requests AS r
            WHERE r.created_at >= %(start)s
              AND r.created_at < %(end)s
            GROUP BY DATE_TRUNC('month', r.created_at)
            ORDER BY month ASC
        """,
        parameters=COMMON_TIME.copy(),
    ),
)


def contracts_by_name() -> dict[str, QueryContract]:
    """Return contracts keyed by their stable benchmark name."""

    return {contract.name: contract for contract in QUERY_CONTRACTS}
