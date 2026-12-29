"""Bind proposed tool calls to verified intent before any aggregate checkout."""

from dataclasses import dataclass

from pydantic import ValidationError

from backend.app.ai.contracts import USABLE, Analysis, Evidence, Pending, Place, Question, Status
from backend.app.ai.geography import Mentions, as_area, candidates
from backend.app.ai.intent import METRICS, Intent
from backend.app.ai.provider import Call
from backend.app.ai.registry import TOOLS


@dataclass(frozen=True)
class Decision:
    calls: list[Call]
    blocked: Status | None = None
    needs: str | None = None


def arguments(draft: Analysis, place: Place, label: str | None) -> dict:
    args = draft.dates.model_dump() if draft.dates else {}
    if draft.metric == "coverage":
        return args
    args.update(place.model_dump(exclude_none=True))
    if label:
        args["category_label"] = label
    if draft.metric == "ranking":
        args.update(dimension=draft.dimension, limit=draft.limit)
    if draft.metric == "trend":
        args["granularity"] = draft.granularity
    return args


def proposal(
    intent: Intent, question: Question, calls: list[Call], evidence: list[Evidence]
) -> Decision:
    """Only fill absent filters. Explicit contradictions cannot be silently repaired.

    Return a separate batch so native assistant/tool transcripts retain the original
    arguments. The registry validates the resulting closed schemas again on dispatch.
    """
    draft = intent.draft
    dated = [c for c in calls if c.name in METRICS]
    analytics = [c for c in dated if METRICS[c.name] != "coverage"]
    reject = Decision([], "clarify")
    if any(c.name not in TOOLS for c in calls):
        return Decision([], "unsupported") if len(calls) > 1 else Decision(calls)
    if dated and intent.refusal:
        return Decision(
            [],
            "invalid_parameters" if intent.refusal == "invalid_parameters" else "clarify",
            intent.pending.needs,
        )
    if dated and not draft.dates:
        return Decision([], "clarify", "dates")
    if analytics and any(
        e.scope and e.tool_name != "get_data_coverage" and e.status in USABLE for e in evidence
    ):
        return reject
    if analytics and not draft.metric:
        return Decision([], "clarify", "metric")
    if analytics:
        valid = {as_area(p).identifier for p in draft.places} | {p.borough for p in draft.places}
        if any(
            e.tool_name == "resolve_area"
            and e.data
            and any(a.identifier not in valid for a in e.data.areas)
            for e in evidence
        ):
            return Decision([], "clarify", "area")
    if analytics and (
        len(analytics) != len(draft.places) or len(analytics) != len(dated) and len(analytics) > 1
    ):
        return Decision([], "clarify", "area")
    if analytics and len(dated) != len(calls):
        return reject  # never run an aggregate alongside an unresolved discovery
    if dated and not analytics and draft.metric not in {None, "coverage"}:
        # A preparatory check cannot establish a numerical answer. Reject even if
        # the provider would otherwise finalize immediately after this batch.
        if any(c.arguments.get(k) != v for c in dated for k, v in draft.dates.model_dump().items()):
            return Decision([], "clarify", "dates")
    if len(dated) > len(analytics) + 1:
        return reject
    remaining = list(draft.places)
    bound = []
    for call in calls:
        args = call.arguments.copy()
        if call.name == "resolve_problem":
            term = str(args.get("name", "")).strip().casefold()
            if intent.discovery:
                if term != intent.discovery.casefold() and not (
                    intent.discovery == "heat" and term == "heating"
                ):
                    return Decision([], "clarify", "problem")
            elif (
                not term
                or intent.delta.clear_problem
                or (draft.metric and term != (draft.category_label or "").casefold())
                or (not draft.metric and term not in question.message.casefold())
            ):
                return Decision([], "clarify", "problem")
        if call.name not in METRICS:
            bound.append(call)
            continue
        if not args and not question.history and len(calls) == 1:
            return Decision(calls)  # schema repair, no executable initial proposal
        expected = draft.dates.model_dump()
        if any(k in args and args[k] != v for k, v in expected.items()):
            return Decision([], "clarify", "dates")
        if call.name != "get_data_coverage":
            metric = METRICS[call.name]
            if draft.metric and metric != draft.metric:
                return Decision([], "clarify", "metric")
            if len(analytics) > 1 and metric != "summary":
                return reject
            label = intent.verified_label(evidence)
            if intent.discovery and not label:
                return Decision([], "clarify", "problem")
            if "category_label" in args and args["category_label"] != label:
                return Decision([], "clarify", "problem")
            if len(remaining) == 1 and len(analytics) == 1:
                target = remaining[0]
            else:
                matches = [
                    p
                    for p in remaining
                    if args.get("borough") == p.borough and args.get("district") == p.district
                ]
                if len(matches) != 1:
                    return Decision([], "clarify", "area")
                target = matches[0]
            remaining.remove(target)
            if any(k in args and args[k] != v for k, v in target.model_dump().items()):
                # A schema-invalid single proposal may use the existing repair loop.
                # It must never check out a connection, even for a partially valid pair.
                try:
                    TOOLS[call.name][0].model_validate(args)
                except ValidationError:
                    if len(calls) == 1:
                        return Decision(calls)
                return Decision([], "clarify", "area")
            expected = arguments(draft, target, label)
            if any(k in args and args[k] != v for k, v in expected.items()):
                return (
                    Decision([], "invalid_parameters", "limit")
                    if args.get("limit") != draft.limit
                    else reject
                )
        merged = {**expected, **args}
        try:
            TOOLS[call.name][0].model_validate(merged)
        except ValidationError:
            if len(calls) > 1:
                return Decision([], "invalid_parameters")
        bound.append(call.model_copy(update={"arguments": merged}))
    return Decision(bound)


def check_resolutions(intent: Intent, batch: list[Evidence]) -> Status | None:
    for item in batch:
        if item.tool_name != "resolve_area" or not item.data or not item.data.areas:
            continue
        if intent.refusal == "ambiguous_area":
            # Do not let a model supply a parent on the user's behalf.
            offered = {a.identifier for a in item.data.areas}
            unresolved = Mentions(numbers=(intent.pending.board,))
            expected = {as_area(p).identifier for p in candidates(unresolved)}
            if item.status != "ambiguous_area" or offered != expected:
                return "clarify"
            continue
        if item.status != "ambiguous_area" or not (
            intent.delta.area.parents or intent.delta.area.numbers or intent.resumed
        ):
            continue
        valid = {as_area(p).identifier for p in intent.draft.places}
        valid.update(p.borough for p in intent.draft.places if p.borough)
        exact = [a for a in item.data.areas if a.identifier in valid]
        if not exact:
            return "clarify"
        if len(exact) == 1:
            item.data.areas = exact
            item.status = "success"
    return None


def clarification(
    intent: Intent, status: Status, needs: str | None, results: list[Evidence]
) -> Pending | None:
    if status not in {"clarify", "invalid_parameters", "ambiguous_problem", "ambiguous_area"}:
        return None
    if status == "ambiguous_problem":
        choices = next((e.data.labels for e in results if e.status == status and e.data), [])
        return Pending(
            needs="problem",
            draft=intent.draft,
            options=choices,
            board=intent.pending.board if intent.pending else None,
        )
    if intent.pending:
        return intent.pending
    if not needs and status != "ambiguous_area":
        return None
    return Pending(
        needs=needs or "area",
        draft=intent.draft,
        discovery=intent.discovery if intent.discovery and len(intent.discovery) <= 100 else None,
    )
