"""Shared edition checks, always within the caller's checked snapshot."""

from calendar import monthrange
from datetime import date, datetime, timedelta

from fastapi import HTTPException
from sqlalchemy import Connection

from backend.app.db.edition import accepted, research
from backend.app.schemas.neighborhood import Availability
from backend.app.schemas.query import Window
from backend.app.services import atlas, evidence, queries


def dataset(c: Connection) -> dict:
    if research():
        # The checkout attests file identity, mode and population. This receipt is
        # from the same immutable image, not a cached query against mutable facts.
        meta = c.info["research"]
        return dict(
            source_key=meta["source_key"],
            dataset_url=meta["dataset_url"],
            accepted_count=meta["count"],
            coverage=dict(
                status="verified",
                version=meta["edition"],
                complete_months=meta["complete_months"],
                partial_months=meta["partial_months"],
            ),
            **{
                k: datetime.fromisoformat(meta[k])
                for k in (
                    "min_created_at",
                    "max_created_at",
                    "latest_observed_at",
                    "latest_ingested_at",
                )
            },
        )
    meta = dict(c.exec_driver_sql(queries.DATASET_SQL).mappings().one())
    try:
        receipt = evidence.receipt("scale-ingestion-v1")
    except HTTPException:
        meta["coverage"] = {"status": "unverified"}
    else:
        meta["coverage"] = atlas.verified_coverage(c, meta, receipt)
    return meta


def month_bounds(receipt: dict) -> dict[str, tuple[datetime, datetime]]:
    """Disjoint whole source-calendar months, including the partial pilot bucket."""
    bounds = {}
    for key in [atlas.PILOT_MONTH, *(m["month"] for m in receipt["months"])]:
        first = datetime.fromisoformat(key)
        if key in bounds or first.day != 1 or first.date().isoformat() != key:
            raise ValueError("Invalid monthly receipt")
        bounds[key] = (first, first + timedelta(days=monthrange(first.year, first.month)[1]))
    return bounds


def assistant_dataset(c: Connection) -> dict:
    """Mutable PostgreSQL gets a fresh scan; sealed artifacts are attested on checkout."""
    if research():
        return dataset(c)
    try:
        receipt = evidence.receipt("scale-ingestion-v1")
    except HTTPException:
        meta = dict(c.exec_driver_sql(queries.DATASET_SQL).mappings().one())
        return {**meta, "coverage": {"status": "unverified"}}
    bounds = month_bounds(receipt)
    params = tuple(value for pair in bounds.values() for value in pair)
    meta = dict(c.exec_driver_sql(queries.dataset_sql(len(bounds)), params).mappings().one())
    counts = dict(zip(bounds, meta.pop("month_counts"), strict=True))
    meta["coverage"] = atlas.verified_coverage(c, meta, receipt, counts=counts)
    return meta


def availability(c: Connection, months: list[date], q: Window) -> Availability:
    start, end = q.start.date(), q.end.date()
    if research():
        _, meta = accepted()
        if start >= date.fromisoformat(meta["first"]) and q.end <= datetime.fromisoformat(
            meta["complete_through"]
        ) + timedelta(days=1):
            return "complete"
        if q.start >= datetime.fromisoformat(meta["last"]) + timedelta(
            days=1
        ) or q.end <= datetime.fromisoformat(meta["first"]):
            return "unavailable"
        return "partial"
    covered = sum(
        max(0, (min(end, m + timedelta(days=monthrange(m.year, m.month)[1])) - max(start, m)).days)
        for m in months
    )
    if covered == (end - start).days:
        return "complete"
    # Outside verified months, a dated observation anywhere in the checked edition
    # establishes partial availability, never completeness. Indexed existence probe;
    # independent of this district's population, no individual data returned.
    if (
        covered
        or c.exec_driver_sql(
            "SELECT EXISTS(SELECT 1 FROM public.service_requests "
            "WHERE created_at >= %s AND created_at < %s)",
            (q.start, q.end),
        ).scalar_one()
    ):
        return "partial"
    return "unavailable"
