"""Turn-local recovery. Never use conversation hints as evidence or rerun a completed read."""

import json
import re

from pydantic import ValidationError

from backend.app.ai.boundary import attempt_signature, pending_signature
from backend.app.ai.contracts import (
    USABLE,
    Answer,
    Attempted,
    Evidence,
    Execution,
    Pending,
    Question,
    Scope,
    Status,
    ValidatedIntent,
)
from backend.app.ai.intent import TOOLS, Intent
from backend.app.ai.registry import TOOLS as REGISTRY
from backend.app.ai.validation import arguments

RECOVERABLE = frozenset(
    {
        "provider_failure",
        "timeout",
        "connect",
        "interrupted",
        "network",
        "transient",
        "server_error",
        "rate_limit",
        "invalid_arguments",
        "truncated",
        "duplicate_id",
        "malformed_response",
        "insufficient_system_resource",
        "aborted",
    }
)
FAILED = frozenset({"provider_failure", "database_timeout", "database_unavailable", "unverified"})


def validate_intent(
    question: Question, intent: Intent, evidence: list[Evidence]
) -> ValidatedIntent | None:
    """Derive a candidate from the user and authenticated state, never from a model patch."""
    draft = intent.draft
    if (
        intent.refusal
        or intent.pending
        or not draft.metric
        or not draft.places
        or not draft.dates
        or intent.delta.unknown_place
        or (
            len(draft.places) > 1
            and (draft.metric != "summary" or draft.places[0] == draft.places[1])
        )
    ):
        return None
    # No implicitly broadened or as-yet unresolved filters. A discovery result is
    # usable only after the registry has found one exact, verified dictionary label.
    label = intent.verified_label(evidence)
    if intent.discovery and (
        not label
        or not any(
            e.tool_name == "resolve_problem"
            and e.status == "success"
            and e.provenance.edition
            and e.data
            and e.data.labels == [label]
            for e in evidence
        )
    ):
        return None
    if re.search(
        r"\b(?:hourly|by hour|by status|by channel|per capita|predict|forecast|"
        r"open requests|why|explain why)\b|为什么|预测|按小时",
        question.message,
        re.I,
    ):
        return None
    if draft.metric == "coverage" and (label or any(p.borough for p in draft.places)):
        return None
    source = (
        "clarification"
        if intent.resumed
        else "attempted"
        if question.attempted
        else "history"
        if question.history
        else "explicit"
    )
    try:
        checked = ValidatedIntent(
            **{**draft.model_dump(), "category_label": label},
            date_source=intent.delta.period.source,
            source=source,
            label_verified=bool(label),
        )
        for place in checked.places:
            REGISTRY[TOOLS[checked.metric]][0].model_validate(arguments(checked, place, label))
        return checked
    except ValidationError:
        return None


def repair_instruction(validated: ValidatedIntent) -> str:
    # No raw assistant text, internal IDs, failed arguments or previously executed calls.
    calls = [
        dict(
            name=TOOLS[validated.metric],
            arguments=arguments(validated, place, validated.category_label),
        )
        for place in validated.places
    ]
    return (
        "The previous proposed step was rejected before execution. Re-propose the complete "
        "requested analytical batch using these validated user filters only. Do not add other "
        "metrics or repeat discovery. If ambiguous, ask for clarification. Data: "
        + json.dumps(calls, ensure_ascii=False, separators=(",", ":"))
    )


def complete(validated: ValidatedIntent | None, evidence: list[Evidence], trace: Execution) -> bool:
    """Only an entire, exact, current-turn, single-snapshot result can replace synthesis."""
    if not validated:
        return False
    name = TOOLS[validated.metric]
    rows = [e for e in evidence if e.tool_name == name]
    if len(rows) != len(validated.places) or len({e.query_id for e in rows}) != len(rows):
        return False
    if any(
        e.scope
        and (
            e.tool_name not in {name, "get_data_coverage"}
            or e.status not in {"success", "empty"}
            or not e.coverage
            or e.coverage.status != "complete"
        )
        for e in evidence
    ):
        return False
    if len({e.batch for e in rows}) != 1 or len({e.provenance.edition for e in rows}) != 1:
        return False
    batch = rows[0].batch
    ops = [op for op in trace.operations if op.batch == batch and op.status == "completed"]
    if len(ops) != 1 or not any(
        e.verification_ms is not None for e in evidence if e.batch == batch
    ):
        return False
    expected = [
        Scope(
            **validated.dates.model_dump(),
            **p.model_dump(),
            category_label=validated.category_label,
        )
        for p in validated.places
    ]
    for e in rows:
        if (
            not e.query_id.startswith(trace.run_id + ":Q")
            or not e.call_id
            or not e.provenance.edition
            or e.status not in {"success", "empty"}
            or not e.coverage
            or e.coverage.status != "complete"
            or e.scope not in expected
            or not any(
                t.get("evidence_id") == e.query_id and t.get("operation_id") == ops[0].operation_id
                for t in trace.timeline
            )
        ):
            return False
        expected.remove(e.scope)
        if validated.metric == "coverage":
            continue
        data = e.data
        if not data:
            return False
        if validated.metric in {"summary", "closure"}:
            if not data.stats or (data.stats.count == 0) != (e.status == "empty"):
                return False
            if validated.metric == "summary" and data.stats.count and len(data.items) != 1:
                return False
        elif (data.granularity, data.dimension, data.limit) != (
            validated.granularity,
            validated.dimension,
            validated.limit,
        ) or bool(data.items) != (e.status == "success"):
            return False
    return not expected


def public_evidence(status: Status, internal: list[Evidence]) -> list[Evidence]:
    if status in USABLE:
        return [e for e in internal if e.status in USABLE]
    if status == "unavailable":
        return [e for e in internal if e.status == "unavailable" and e.data is None]
    if status in {"ambiguous_area", "ambiguous_problem", "unsupported"}:
        return [
            e
            for e in internal
            if (e.status == status or (status.startswith("ambiguous_") and e.status == "success"))
            and e.tool_name in {"resolve_area", "resolve_problem", "unknown"}
            and not e.scope
            and not (e.data and (e.data.items or e.data.stats))
        ]
    return []


def commit_reference(
    answer: Answer,
    question: Question,
    intent: Intent | None,
    validated: ValidatedIntent | None,
    pending: Pending | None,
    *,
    rejected: bool,
) -> None:
    """Publish exactly one pending or failed reference alongside the last successful history."""
    x = answer.execution
    status = answer.status
    if status in USABLE:
        return
    if status in {"unsupported", "cancelled"}:
        answer.pending, answer.attempted = question.pending, question.attempted
        return
    if status in FAILED and intent and not rejected:
        if validated and validated.metric != "coverage":
            ref = Attempted(
                intent=validated,
                turn_id=x.turn_id,
                conversation_id=x.conversation_id,
                status=status,
                stage=x.stage,
            )
            answer.attempted = ref.model_copy(
                update={"proof": attempt_signature(ref, answer.history)}
            )
            x.attempted_retained = True
            return
        pending = intent.pending
        if not pending and intent.discovery:
            pending = Pending(needs="problem", draft=intent.draft)
    if rejected and not pending and intent and status in FAILED | {"clarify", "invalid_parameters"}:
        # Do not inherit either an unconfirmed proposal or a stale, older success.
        pending = Pending(needs=x.blocked_slot or "metric", draft=intent.draft)
    if pending:
        answer.pending = pending.model_copy(
            update={"proof": pending_signature(pending, answer.history)}
        )
    elif status not in FAILED:
        answer.pending, answer.attempted = question.pending, question.attempted


def finish_recovery(answer: Answer) -> None:
    x = answer.execution
    x.published_ids = [e.query_id for e in answer.evidence]
    status = answer.status
    if status in {"success", "empty"}:
        x.outcome = (
            "degraded_success"
            if x.fallback
            else "recovered_success"
            if x.recovery or x.attempted_parent
            else "normal_success"
        )
    elif status in {"partial", "unavailable", "unsupported", "cancelled"}:
        x.outcome = status
    elif status in {"ambiguous_area", "ambiguous_problem", "clarify", "invalid_parameters"}:
        x.outcome = "clarification_required"
    else:
        x.outcome = "failed"
    # Attribute requests by ID/round, not by summing nested retry timers. A replacement
    # proposal can itself incur an HTTP retry; never charge that request twice.
    replacement = {
        e.round_number for e in x.recovery if e.strategy in {"proposal_repair", "schema_repair"}
    }
    additional = [a for a in x.attempts if a.retry or a.round_number in replacement]
    x.additional_http = len(additional)
    x.reused_tools = len({q for e in x.recovery for q in e.reused_evidence})
    x.recovery_attempts = len(x.recovery)
    end = 0.0
    for event in x.recovery:
        stop = event.offset_ms + event.duration_ms
        x.recovery_ms += max(0, stop - max(end, event.offset_ms))
        end = max(end, stop)
    x.recovery_ms = round(x.recovery_ms, 3)
    for source, dest in [
        ("estimated_usd", "additional_usd"),
        ("input_tokens", "additional_input"),
        ("output_tokens", "additional_output"),
    ]:
        values = [getattr(a, source) for a in additional]
        setattr(x, dest, None if None in values else sum(values))
