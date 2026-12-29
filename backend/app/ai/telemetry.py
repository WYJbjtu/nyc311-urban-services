"""Local timing only: no SQL text, parameters, identifiers from the provider or tool payloads."""

from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from time import perf_counter
from typing import Any

from pydantic import ValidationError
from sqlalchemy import Connection, Engine, event

from backend.app.ai.contracts import DBOperation, Evidence
from backend.app.ai.provider import Call
from backend.app.ai.registry import TOOLS
from backend.app.ai.resources import CURRENT, Meter
from backend.app.db.reader import Reader
from backend.app.services.queries import DATASET_SQL

_WORKER: ContextVar[tuple[DBOperation, float] | None] = ContextVar("reader_timing", default=None)
ACTIVE_OP: ContextVar[DBOperation | None] = ContextVar("analyst_operation", default=None)


def milliseconds(start: float) -> float:
    return round((perf_counter() - start) * 1000, 3)


def acquired(c: Connection) -> None:
    if ctx := _WORKER.get():
        op, start = ctx
        op.checkout_ms = milliseconds(start)


def classify(sql: str) -> str:
    if sql == DATASET_SQL:
        return "metadata"
    if " AS month_counts" in sql:
        return "population_and_months"
    if "GROUP BY date_trunc('month',created_at)" in sql:
        return "month_counts"
    if "etl_v2.parts" in sql:
        return "manifest"
    if sql.startswith("SET LOCAL") or "alembic_version" in sql:
        return "snapshot"
    return "query"


def before(c: Connection, cursor: Any, sql: str, params: Any, context: Any, many: bool) -> None:
    if ctx := _WORKER.get():
        op, _ = ctx
        context.cityquery_started = perf_counter()
        op.queries.append(
            dict(
                query_id=f"{op.operation_id}:S{len(op.queries) + 1}",
                kind=classify(sql),
                elapsed_ms=None,
            )
        )


def after(c: Connection, cursor: Any, sql: str, params: Any, context: Any, many: bool) -> None:
    if ctx := _WORKER.get():
        ctx[0].queries[-1]["elapsed_ms"] = milliseconds(context.cityquery_started)


class TracedReader(Reader):
    """Time the original Reader on its owning worker; all checks and SQL are unchanged."""

    def __init__(self, engine: Engine | None) -> None:
        super().__init__(engine)
        if engine is not None:
            for name, fn in (
                ("begin", acquired),
                ("before_cursor_execute", before),
                ("after_cursor_execute", after),
            ):
                if not event.contains(engine, name, fn):
                    event.listen(engine, name, fn)

    @contextmanager
    def snapshot(self) -> Iterator[Connection]:
        meter = CURRENT.get()
        if not meter or not meter.trace.operations:
            with super().snapshot() as conn:
                yield conn
            return
        op = ACTIVE_OP.get() or meter.trace.operations[-1]
        start = perf_counter()
        token = _WORKER.set((op, start))
        try:
            with super().snapshot() as conn:
                yield conn
        finally:
            _WORKER.reset(token)
            if op.checkout_ms is not None:
                op.transaction_ms = round(milliseconds(start) - op.checkout_ms, 3)


def record_batch(
    meter: Meter, calls: list[Call], batch: list[Evidence], offset: float, recovery: bool
) -> tuple:
    x = meter.trace
    errors = []
    duration = round(meter.elapsed() - offset, 3)
    op = x.operations[-1] if x.operations and x.operations[-1].batch == x.model_calls else None
    for i, (call, e) in enumerate(zip(calls, batch, strict=True), 1):
        if e.status == "invalid_parameters" and call.name in TOOLS:
            try:
                TOOLS[call.name][0].model_validate(call.arguments)
            except ValidationError as exc:
                errors.extend(
                    (
                        call.name,
                        "extra" if err["type"] == "extra_forbidden" else str(err["loc"]),
                        err["type"],
                    )
                    for err in exc.errors(include_input=False)
                )
        x.timeline.append(
            dict(
                tool_id=f"{x.run_id}:T{len(x.timeline) + 1}",
                evidence_id=e.query_id,
                batch=e.batch,
                position=i,
                batch_size=len(calls),
                execution="serial",
                tool=e.tool_name,
                offset_ms=offset,
                batch_ms=duration,
                tool_ms=e.db_ms if e.db_ms is not None else duration if len(calls) == 1 else None,
                operation_id=op.operation_id if op and e.db_ms is not None else None,
                status=e.status,
                recovery=recovery,
                bytes=len(e.model_dump_json().encode()),
            )
        )
    return tuple(sorted(set(errors)))
