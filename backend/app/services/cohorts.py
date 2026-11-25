"""Application-specific query shapes: include only active predicates, never client SQL."""

from typing import Any

from sqlalchemy import Connection, RowMapping

from backend.app.schemas.query import Window


def predicate(values: dict[str, Any]) -> str:
    terms = ["r.created_at >= %(start)s", "r.created_at < %(end)s"]
    for param, column in [
        ("borough", "administrative_area"),
        ("agency_code", "agency_code"),
        ("channel", "submission_channel"),
        ("status", "status"),
        ("community_board", "community_board"),
    ]:
        if values.get(param) is not None:
            terms.append(f"r.{column} = %({param})s")
    if values.get("category_label") is not None:
        terms.append(
            "r.category_id = (SELECT category_id FROM categories "
            "WHERE category_label=%(category_label)s)"
        )
    return " AND ".join(terms)


def area_sql(values: dict[str, Any]) -> str:
    board = "r.community_board" if values.get("borough") is not None else "NULL::text"
    return f"""SELECT r.administrative_area, {board} AS reported_board, count(*) AS request_count
        FROM service_requests r WHERE {predicate(values)} GROUP BY 1,2
        ORDER BY 3 DESC,1 NULLS LAST,2 NULLS LAST"""


def areas(conn: Connection, query: Window, limit: int) -> list[RowMapping]:
    p = query.model_dump()
    return list(
        conn.exec_driver_sql(area_sql(p) + " LIMIT %(max)s", {**p, "max": limit}).mappings()
    )
