"""Resolve only high-confidence calendar/geographic references, never invent an area."""

import re

from backend.app.ai.contracts import Dates
from backend.app.ai.decisions import Context, Decision, Draft
from backend.app.ai.geography import candidates, extract
from backend.app.ai.meaning import DEFAULT
from backend.app.ai.periods import period
from backend.app.ai.semantic import Query, Table
from backend.app.schemas.geography import DISTRICTS


def relative_period(message: str, prior: Context, tables: list[Table]) -> Dates | None:
    """Only resolve relative dates when the prior evidence has one unambiguous anchor."""
    spans = {
        (t.query.start, t.query.end_inclusive)
        for t in tables
        if t.id in prior.previous_sources and t.query and t.coverage == "complete"
    }
    if len(spans) != 1:
        return None
    start, end = spans.pop()
    resolved = period(message, Dates(start=start, end_inclusive=end))
    return resolved.dates if resolved.source == "relative" else None


def period_issue(required: Dates | None, tables: list[Table]) -> str | None:
    if required and not any(
        (window.start, window.end_inclusive) == (required.start, required.end_inclusive)
        for t in tables
        if t.query
        for window in (t.query, t.query.baseline)
        if window
    ):
        return "Include the resolved relative period. Never substitute a different month."
    return None


def unresolved_board(message: str, prior: Context, tables: list[Table]) -> int | None:
    area = extract(message)
    if area.parents or len(area.numbers) != 1 or len(candidates(area)) < 2:
        return None
    parents = {
        b for t in tables if t.id in prior.previous_sources and t.query for b in t.query.boroughs
    }
    return None if len(parents) == 1 else area.numbers[0]


def area_prompt(message: str, n: int, d: Decision, zh: bool) -> Decision:
    """A bare board number is genuinely ambiguous. Retain the entire plan, not just a count."""
    pending = d.clarify or Draft(slot="area")
    proposed = pending.scope or (d.queries[0] if d.queries else Query())
    dates = period(message, DEFAULT)
    data = proposed.model_dump(exclude={"boroughs", "districts"})
    if dates.source == "explicit" and dates.dates:
        data.update(dates.dates.model_dump())
    grain = pending.grain
    for name, pattern in {
        "day": r"daily|each day|每天|每日",
        "week": r"weekly|each week|每周|按周",
        "month": r"monthly|each month|每月|逐月",
    }.items():
        if re.search(pattern, message, re.I):
            grain = name
    question = (
        "你指的是哪个行政区的社区委员会辖区？"
        if zh
        else "Which borough is that community district in?"
    )
    return Decision(
        goals=d.goals,
        basis=d.basis,
        answer=question,
        clarify=Draft(
            slot="area", district_number=n, scope=Query.model_validate(data), grain=grain
        ),
    )


def clarification(slot: str, zh: bool) -> str:
    en, cn = {
        "area": ("Which borough or reported community district do you mean?", "你指的是哪个区？"),
        "category": ("Which kind of issue do you mean?", "你想了解哪一类问题？"),
        "period": ("Which periods should I compare?", "你希望比较哪些时段？"),
        "comparison": ("What should I use for the comparison?", "你希望和什么情况作比较？"),
        "goal": ("What would you like to find out?", "你最想了解什么？"),
    }[slot]
    return cn if zh else en


def resumed_board(message: str, prior: Context) -> int | None:
    if not prior.pending or not prior.pending.district_number:
        return None
    area = extract(message)
    if len(area.parents) != 1 or area.numbers or len(message.split()) > 6:
        return None
    return next(
        (
            d
            for d, (b, _) in DISTRICTS.items()
            if b == area.parents[0] and d % 100 == prior.pending.district_number
        ),
        None,
    )


def resume_issue(board: int, prior: Context, tables: list[Table]) -> str | None:
    pending = prior.pending
    scopes = [t.query for t in tables if t.query and t.query.districts == [board]]
    if not scopes:
        return "Apply the resolved reported district code, not the entire borough."
    if pending.scope:
        scopes = [
            q
            for q in scopes
            if (q.start, q.end_inclusive) == (pending.scope.start, pending.scope.end_inclusive)
        ]
        if not scopes:
            return "Restore the pending date selection."
        for field in ("agencies", "categories", "exclude"):
            values = getattr(pending.scope, field)
            if values:
                scopes = [q for q in scopes if set(getattr(q, field)) == set(values)]
                if not scopes:
                    return "Restore the pending categories, exclusions and agencies."
    if pending.grain and not any(pending.grain in q.group_by for q in scopes):
        return "Restore the pending time grain as well as the other objectives."
    return None
