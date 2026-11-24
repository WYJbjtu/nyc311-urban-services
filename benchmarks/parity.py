"""Independent bounded oracle on the frozen cohort; never export its record rows."""

from collections import Counter, defaultdict
from datetime import datetime
from math import isclose
from statistics import median

from sqlalchemy import Connection

from benchmarks.query_contracts import QueryContract


def null_last(x: str | None) -> tuple[bool, str]:
    return x is None, x or ""


def reference(c: Connection, case: QueryContract) -> tuple[list[tuple], int]:
    name = case.name[:2]
    p = case.parameters
    distance = "NULL::float8"
    params = {}
    if name == "q5":
        # Full distance scan, not the indexed ST_DWithin predicate under test.
        distance = (
            "ST_Distance(r.position,ST_SetSRID("
            "ST_MakePoint(%(longitude)s,%(latitude)s),4326)::geography)"
        )
        params = {k: p[k] for k in ("longitude", "latitude")}
    rows = (
        c.exec_driver_sql(
            f"""SELECT r.request_id,r.external_request_id,r.agency_code,r.status,
        r.created_at,r.closed_at,r.administrative_area,r.community_board,r.submission_channel,
        (SELECT category_label FROM public.categories WHERE category_id=r.category_id) AS label,
        (SELECT display_name FROM public.agencies a WHERE (a.source_id,a.agency_code)=
            (r.source_id,r.agency_code)) AS display_name,{distance} AS metres
        FROM pg_temp.cohort r""",
            params,
        )
        .mappings()
        .all()
    )
    for bound in ("start", "end"):
        if p.get(bound):
            t = datetime.fromisoformat(p[bound])
            rows = [
                r
                for r in rows
                if r.created_at is not None
                and (r.created_at >= t if bound == "start" else r.created_at < t)
            ]
    for param, col in [
        ("category_label", "label"),
        ("borough", "administrative_area"),
        ("agency_code", "agency_code"),
        ("channel", "submission_channel"),
        ("status", "status"),
    ]:
        if p.get(param) is not None:
            rows = [r for r in rows if r[col] == p[param]]
    n = len(rows)
    if name == "q1":
        ordered = sorted(rows, key=lambda r: (r.created_at, r.request_id), reverse=True)
        if p["last_time"] is not None:
            ordered = [
                r for r in ordered if (r.created_at, r.request_id) < (p["last_time"], p["last_id"])
            ]
        return [
            tuple(
                r[k]
                for k in (
                    "request_id",
                    "external_request_id",
                    "agency_code",
                    "label",
                    "status",
                    "created_at",
                    "closed_at",
                    "administrative_area",
                    "submission_channel",
                    "display_name",
                )
            )
            for r in ordered[: p["limit"]]
        ], n
    if name in ("q2", "q4"):
        counts = Counter(
            (r.agency_code, r.label)
            if name == "q2"
            else (r.administrative_area, r.community_board if p["borough"] is not None else None)
            for r in rows
        )
        return sorted(
            [(*k, v) for k, v in counts.items()],
            key=lambda r: (-r[2], null_last(r[0]), null_last(r[1])),
        ), n
    if name == "q3":
        grouped = defaultdict(list)
        for r in rows:
            grouped[r.label].append(r)
        out = []
        for label, group in grouped.items():
            closed = [r for r in group if r.status == "Closed"]
            hours = [
                (r.closed_at - r.created_at).total_seconds() / 3600
                for r in closed
                if r.closed_at is not None
            ]
            eligible = [x for x in hours if x >= 0]
            out.append(
                (
                    label,
                    len(group),
                    len(closed),
                    len(closed) - len(hours),
                    len(hours) - len(eligible),
                    len(group) - len(closed),
                    sum(x > 365 * 24 for x in eligible),
                    len(eligible),
                    median(eligible) if eligible else None,
                )
            )
        return sorted(out, key=lambda r: (r[-1] is None, -(r[-1] or 0), null_last(r[0]))), n
    if name == "q5":
        inside = sorted(
            (r for r in rows if r.metres is not None and r.metres <= p["radius_metres"]),
            key=lambda r: (r.metres, r.request_id),
        )
        n = len(inside)
        if p["last_distance"] is not None:
            inside = [
                r for r in inside if (r.metres, r.request_id) > (p["last_distance"], p["last_id"])
            ]
        return [
            (r.request_id, r.external_request_id, r.created_at, r.agency_code, r.status, r.metres)
            for r in inside[: p["limit"]]
        ], n
    if name != "q6":
        raise ValueError("unknown contract")
    return sorted(
        Counter(datetime(r.created_at.year, r.created_at.month, 1) for r in rows).items()
    ), n


def verify(actual: list, expected: list) -> None:
    if len(actual) != len(expected):
        raise RuntimeError("reference count differs")
    for a, e in zip(actual, expected, strict=True):
        for x, y in zip(a, e, strict=True):
            if x != y and not (
                isinstance(x, float)
                and isinstance(y, float)
                and isclose(x, y, rel_tol=1e-12, abs_tol=1e-8)
            ):
                raise RuntimeError("reference ordered result differs")
