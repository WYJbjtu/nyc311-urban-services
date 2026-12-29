"""Separate evidence availability from what the analyst actually showed the reader."""

import re

from backend.app.ai.decisions import Context, Goal, Landmark, Reply, Trace, View, public_question
from backend.app.ai.grounding import CALENDAR, UNBOUND, evidence_goals
from backend.app.ai.semantic import Table


def landmarks(prior: Context, reply: Reply, kept: list[Table]) -> list[Landmark]:
    known = {t.id for t in kept}
    history = [p for p in prior.investigations if set(p.sources) <= known]
    if reply.evidence and reply.execution.purpose != "discuss" and reply.references:
        history.append(
            Landmark(
                goals=reply.execution.objectives,
                sources=[t.id for t in reply.evidence if t.id in known],
                cited_cells=[c for c in reply.references if c.split(".")[0] in known][:20],
                views=[v for v in reply.views if v.source in known],
            )
        )
    return history[-3:]


def capacity(tables: list[Table], trace: Trace) -> set[Goal]:
    got = evidence_goals(tables)
    if "geography" not in trace.obligations and any(
        t.query and t.total is not None and (t.query.boroughs or t.query.districts) for t in tables
    ):
        # A fixed geographic filter is not a request for a new geographic breakdown.
        got.add("geography")
    if "comparison" in trace.objectives and "time" not in trace.obligations:
        # Two independently measured windows of the same cohort are temporal
        # evidence too. They cannot replace an explicitly requested time series.
        seen = {}
        for t in tables:
            if (
                t.query
                and t.total is not None
                and t.coverage == "complete"
                and not t.query.baseline
            ):
                key = t.query.model_dump_json(exclude={"start", "end_inclusive"})
                span = (t.query.start, t.query.end_inclusive)
                if seen.setdefault(key, span) != span:
                    got.add("time")
    visible = {t.id for t in tables if t.query}
    batches = {op["batch"] for op in trace.timeline if op.get("evidence_id") in visible}
    if any(t.reused and t.query for t in tables):
        batches.add(0)
    if len(batches) >= 2:
        got.add("discovery")
    return got


def check_delivery(
    trace: Trace,
    delivered: list[Table],
    references: list[str],
    views: list[View],
    available: set[Goal],
    feedback: list[str],
    derived: set[str],
) -> None:
    # Aggregation success is not completion. A metric needs to be cited (or shown in a
    # suitable visual); for changes/rank, the metric must belong to the paired operation.
    for goal, fields in [
        ("drivers", {"contribution", "delta", "net"}),
        ("rank_change", {"rank_delta", "before_rank"}),
        ("share", {"share", "before_share", "share_delta"}),
        ("closure", {"hours", "p25", "p75", "eligible", "closed", "closed_percent"}),
    ]:
        if goal not in available or fields & derived:
            continue
        sources = {
            t.id
            for t in delivered
            if t.query and (goal not in {"drivers", "rank_change"} or t.query.baseline)
        }
        if (
            not any(
                ref.split(".")[0] in sources and ref.split(".")[-1] in fields for ref in references
            )
            and not any(
                v.source in sources
                and (v.metric in fields or (v.kind == "table" and goal == "rank_change"))
                for v in views
            )
            and not any(t.contrast and t.contrast.metric in fields for t in delivered)
        ):
            available.discard(goal)
    missing = set(trace.objectives) - available
    if "discovery" in missing:
        feedback.append(
            "Investigate a pattern from the first observations in a subsequent query. "
            "Cite both stages; do not stop at an inventory."
        )
    if {"drivers", "rank_change"} & missing:
        feedback.append(
            "Compare both periods in one query with baseline, non-time groups and top. "
            "Cite paired delta/contribution or before_rank and rank."
        )
    if "share" in missing:
        feedback.append("Use a grouped table. Cite share and identify its base, not only count.")
    trace.delivered_by = {}
    for goal in sorted(available.intersection(trace.objectives)):
        if goal in {"explanation", "discussion", "coverage"}:
            continue
        trace.delivered_by[goal] = [t.id for t in delivered if goal in evidence_goals([t])] or [
            t.id for t in delivered
        ]


def suggestion(text: str, tables: list[Table]) -> str | None:
    # Editable question only. No arbitrary action, hidden parameters or factual caption.
    if not tables or not text or len(text) > 160 or not text.endswith(("?", "？")):
        return None
    if (
        not public_question(text)
        or UNBOUND.search(CALENDAR.sub("", text))
        or re.search(r"\[|\]|\n", text)
    ):
        return None
    return text
