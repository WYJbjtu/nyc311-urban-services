"""Offline planner for bounded English/Chinese regression. Not a learned model."""

import re

from backend.app.ai.contracts import Question
from backend.app.ai.intent import TOOLS, interpret
from backend.app.ai.provider import Call, Exchange, Turn
from backend.app.ai.validation import arguments


def call(tool: str, **args: object) -> Turn:
    return Turn(calls=[Call(id="call", name=tool, arguments=args)])


def plan(question: Question, history: list[Exchange]) -> Turn:
    text = " ".join(question.message.lower().split())
    intent = interpret(question)
    draft = intent.draft
    if history and any(e.scope for _, batch in history for e in batch):
        return Turn(final="ANSWER")
    if history and text.startswith(("resolve ", "find area ", "which labels", "find labels")):
        return Turn(final="ANSWER")
    if re.search(
        r"\b(?:by address|open requests|traffic speed|per capita|forecast|predict|"
        r"hourly|by hour|by zip|by status|by channel|last year)\b",
        text,
    ):
        return Turn(final="UNSUPPORTED")
    if intent.delta.unknown_place:
        if intent.delta.area.parents or history:
            return Turn(final="AREA")
        return call("resolve_area", name=intent.delta.unknown_place)
    if intent.refusal == "ambiguous_area":
        return call("resolve_area", name=f"district {intent.pending.board}")
    if intent.pending:
        if intent.pending.needs == "limit" and intent.delta.limit is not None and draft.places:
            args = arguments(draft, draft.places[0], draft.category_label)
            return call("get_grouped_statistics", **{**args, "limit": intent.delta.limit})
        return Turn(
            final={"dates": "DATES", "area": "AREA", "problem": "PROBLEM"}.get(
                intent.pending.needs, "CLARIFY"
            )
        )
    if not history:
        if intent.discovery:
            return call("resolve_problem", name=intent.discovery)
        if text.startswith(("resolve ", "find area ")):
            return call("resolve_area", name=text.split(" ", 1)[1].removeprefix("area ").strip("?"))
    if not draft.metric:
        return Turn(final="ANSWER" if history else "UNSUPPORTED")
    label = intent.verified_label([item for _, batch in history for item in batch])
    return Turn(
        calls=[
            Call(id=f"analysis{i}", name=TOOLS[draft.metric], arguments=arguments(draft, p, label))
            for i, p in enumerate(draft.places)
        ]
    )


class Deterministic:
    name = "deterministic"
    model = "deterministic-demo-v1"

    async def complete(
        self, question: Question, history: list[Exchange], tools: list[dict]
    ) -> Turn:
        return plan(question, history)
