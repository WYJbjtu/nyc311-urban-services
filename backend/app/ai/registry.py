"""Closed tool allowlist. The only data sources are existing application services."""

from collections.abc import Awaitable, Callable
from datetime import date
from time import perf_counter
from typing import get_args

from fastapi import HTTPException
from pydantic import ValidationError
from sqlalchemy import Connection

from backend.app.ai.contracts import (
    Coverage,
    Dates,
    Evidence,
    Provenance,
    Ranking,
    Result,
    Scope,
    Status,
    Term,
    ToolName,
    Trend,
)
from backend.app.ai.geography import resolve_area
from backend.app.ai.provider import Call
from backend.app.db.reader import DatabaseUnavailable, QueryTimeout, SchemaUnavailable
from backend.app.schemas.atlas import Group, Stats
from backend.app.schemas.query import Lookup, Parameters
from backend.app.schemas.responses import Dataset
from backend.app.services import atlas, coverage, queries

TOOLS: dict[str, tuple[type[Parameters], str]] = {
    "resolve_area": (
        Term,
        "Find NYC, borough or reported district by name/code. Returns candidates; "
        "ask which if ambiguous. No neighborhoods.",
    ),
    "resolve_problem": (
        Term,
        "Find exact first-level problem labels by term. Ask if multiple, "
        "even if one equals the term. Not a combined count.",
    ),
    "get_data_coverage": (
        Dates,
        "Check exact dates against the installed edition. Returns complete "
        "and partial months and interval availability, not a count.",
    ),
    "get_area_summary": (
        Scope,
        "Request count, closed share, eligible median hours and first-ranked "
        "problem for an exact cohort. Use twice to compare.",
    ),
    "get_grouped_statistics": (
        Ranking,
        "Top request counts by problems, agencies, reported boroughs "
        "(city only) or boards/districts (one borough). Count desc, label asc.",
    ),
    "get_request_trend": (
        Trend,
        "Observed counts by day (up to 92 days), Monday week or calendar "
        "month. Counts clipped to inclusive dates.",
    ),
    "get_closure_statistics": (
        Scope,
        "Cohort counts, eligibility, exclusions, currently Closed "
        "percentage and eligible median recorded wall-clock hours.",
    ),
}
DEFINITIONS = [
    {"name": name, "description": desc, "parameters": schema.model_json_schema()}
    for name, (schema, desc) in TOOLS.items()
]
MAX_RESULT_BYTES = 12288
type Snapshot = Callable[[Callable[[Connection], None]], Awaitable[None]]


def dictionary(c: Connection) -> list[str]:
    labels: list[str] = []
    after = None
    for _ in range(10):
        page = queries.lookup(c, "categories", Lookup(after=after))
        labels.extend(row["category_label"] for row in page["items"])
        after = page["next_after"]
        if after is None:
            return labels
    raise HTTPException(503, "group_budget_exceeded")


def resolve_problem(name: str, labels: list[str]) -> list[str]:
    key = name.strip().casefold()
    if key in {"heating", "heating problems", "heating complaints", "no heat"}:
        key = "heat"
    return [label for label in labels if key in label.casefold()]


def resolve(item: Evidence, term: Term, labels: list[str]) -> None:
    if item.tool_name == "resolve_area":
        areas = resolve_area(term.name)
        item.data = Result(areas=areas)
        item.status = "ambiguous_area" if len(areas) > 1 else "success" if areas else "unsupported"
    else:
        matches = resolve_problem(term.name, labels)
        item.data = Result(labels=matches[:20], truncated=len(matches) > 20)
        item.status = (
            "ambiguous_problem" if len(matches) > 1 else "success" if matches else "unsupported"
        )
        item.warnings.append("Exact first-level labels, not a combined category or incident type.")
    if item.status == "unsupported":
        item.warnings.append(
            "No supported match. Choose a listed borough, district or exact label."
        )


def aggregate(c: Connection, item: Evidence, args: Dates, edition: Dataset) -> None:
    q = args.cohort()
    months = edition.coverage.complete_months
    state = coverage.availability(c, [date.fromisoformat(m) for m in months], q)
    item.coverage = Coverage(
        status=state, complete_months=months, partial_months=edition.coverage.partial_months
    )
    item.status = "success" if state == "complete" else state
    if state == "partial":
        item.warnings.append("Partial coverage. Observed requests only, not a full-period total.")
    if item.tool_name == "get_data_coverage" or state == "unavailable":
        return
    if isinstance(args, Ranking):
        view = args.dimension if args.dimension in {"problems", "agencies"} else "areas"
        rows = atlas.groups(c, q, view)
        item.data = Result(
            items=[Group(**r) for r in rows[: args.limit]],
            dimension=args.dimension,
            limit=args.limit,
            truncated=len(rows) > args.limit,
        )
        if item.data.truncated:
            item.warnings.append("Top groups only; equal counts ordered by label, missing last.")
            if rows[args.limit - 1]["count"] == rows[args.limit]["count"]:
                item.warnings.append("A tie extends beyond the requested limit.")
        if args.dimension == "districts":
            item.warnings.append(
                "Reported boards; only regular borough/board pairs have district IDs."
            )
        observed = bool(rows)
    elif isinstance(args, Trend):
        view = "trends" if args.granularity == "monthly" else args.granularity
        items = [Group(**r) for r in atlas.groups(c, q, view)]
        item.data = Result(items=items, granularity=args.granularity)
        item.warnings.append(
            "Calendar starts (Monday weeks); counts clipped to selection. "
            "Only observed buckets are listed."
        )
        observed = bool(items)
    else:
        stats = Stats(**atlas.stats(c, q))
        observed = bool(stats.count)
        leading = []
        if observed and item.tool_name == "get_area_summary":
            rows = atlas.groups(c, q, "problems")
            if sum(r["count"] for r in rows) != stats.count:
                raise ValueError("Inconsistent partition")
            leading = [Group(**rows[0])]
            if len(rows) > 1 and rows[0]["count"] == rows[1]["count"]:
                item.warnings.append("Tied for first; showing the first label in database order.")
        item.data = Result(stats=stats, items=leading)
    if not observed:
        if state == "partial":
            item.data = None
            item.warnings.append("No observations in the covered portion. Total unknown.")
        else:
            item.status = "empty"


def query(c: Connection, pending: list[tuple[Evidence, Parameters]]) -> None:
    edition = None
    labels = None
    for item, args in pending:
        start = perf_counter()
        try:
            if edition is None:
                try:
                    edition = Dataset(**coverage.assistant_dataset(c))
                finally:
                    item.verification_ms = round((perf_counter() - start) * 1000, 2)
            if edition.coverage.status != "verified" or not edition.coverage.version:
                item.status = "unverified"
                continue
            item.provenance = Provenance(edition=edition.coverage.version)
            if isinstance(args, Term) or isinstance(args, Scope) and args.category_label:
                if labels is None:
                    labels = dictionary(c)
                if isinstance(args, Term):
                    resolve(item, args, labels)
                    continue
                if args.category_label not in labels:
                    item.status = "invalid_parameters"
                    item.scope = None
                    item.warnings.append("Use resolve_problem for an exact category label.")
                    continue
            if isinstance(args, Dates):
                aggregate(c, item, args, edition)
        finally:
            item.db_ms = round((perf_counter() - start) * 1000, 2)


async def dispatch(
    calls: list[Call], snapshot: Snapshot, run_id: str, offset: int, *, batch: int = 1
) -> list[Evidence]:
    pending = []
    results = []
    for n, call in enumerate(calls, offset + 1):
        name = call.name if call.name in get_args(ToolName) else "unknown"
        item = Evidence(
            query_id=f"{run_id}:Q{n}",
            tool_name=name,
            status="unsupported",
            call_id=call.id,
            batch=batch,
        )
        results.append(item)
        if name not in TOOLS:
            continue
        try:
            args = TOOLS[name][0].model_validate(call.arguments)
        except ValidationError:
            item.status = "invalid_parameters"
            item.warnings.append(
                "Check exact dates, label, dimensions, limits and district pairing."
            )
            continue
        if name == "resolve_area":
            resolve(item, args, [])
        else:
            if isinstance(args, Dates):
                item.scope = Scope(**args.model_dump(include=set(Scope.model_fields)))
            pending.append((item, args))
    if pending:
        error: Status | None = None
        try:
            await snapshot(lambda c: query(c, pending))
        except QueryTimeout:
            error = "database_timeout"
        except (DatabaseUnavailable, SchemaUnavailable, ValueError):
            error = "database_unavailable"
        except HTTPException as exc:
            if exc.status_code == 499:
                raise
            error = "suppressed" if exc.detail == "area_not_disclosed" else "budget_exhausted"
        if error:
            # A failed transaction invalidates the whole batch, not just its last call.
            for item, _ in pending:
                item.status, item.data, item.coverage, item.scope = error, None, None, None
                item.warnings.clear()
    for item in results:
        if len(item.model_dump_json().encode()) > MAX_RESULT_BYTES:
            item.status, item.data, item.warnings = "budget_exhausted", None, []
    return results
