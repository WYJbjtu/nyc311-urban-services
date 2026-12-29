"""Progress-aware serial tool loop. No connection is held while awaiting the provider."""

import asyncio
from collections.abc import Callable
from time import perf_counter
from typing import Protocol

from fastapi import HTTPException
from pydantic import ValidationError
from sqlalchemy import Connection

from backend.app.ai.answers import render
from backend.app.ai.boundary import RESTRICTED, approved, trusted
from backend.app.ai.contracts import (
    USABLE,
    Answer,
    DBOperation,
    Evidence,
    Execution,
    Question,
    Recovery,
    Status,
    ValidatedIntent,
)
from backend.app.ai.intent import Intent, interpret
from backend.app.ai.provider import Exchange, Provider, ProviderError, Turn
from backend.app.ai.recovery import (
    FAILED,
    RECOVERABLE,
    commit_reference,
    complete,
    finish_recovery,
    public_evidence,
    repair_instruction,
    validate_intent,
)
from backend.app.ai.registry import DEFINITIONS, TOOLS, Snapshot, dispatch
from backend.app.ai.resources import CURRENT, HISTORICAL, Meter, Policy, Progress, identifier, now
from backend.app.ai.telemetry import milliseconds, record_batch
from backend.app.ai.validation import check_resolutions, clarification, proposal

MODEL_TIMEOUT = 9


class AnalysisStrategy(Protocol):
    async def run(self, question: Question, snapshot: Snapshot) -> Answer: ...


def decision(turn: Turn, history: list[Exchange]) -> Status:
    if history:
        recent = history[-1][1]
        for result in recent:
            if result.status not in USABLE:
                return result.status
    if turn.final == "UNSUPPORTED":
        return "unsupported"
    if turn.final != "ANSWER":
        return "clarify"
    if not history:
        return "provider_failure"  # refusing a factual answer without evidence
    if any(r.status == "partial" for _, batch in history for r in batch):
        return "partial"
    return "empty" if all(r.status == "empty" for r in recent) else "success"


def usage(total: int | None, value: int | None, first: bool) -> int | None:
    if first:
        return value
    return None if total is None or value is None else total + value


class ToolCallingStrategy:
    def __init__(
        self,
        provider: Provider | None,
        trace_sink: Callable[[dict], None] | None = None,
        *,
        policy: Policy | None = None,
        campaign_id: str = "local-ui",
        session_id: str | None = None,
    ) -> None:
        self.provider = provider
        self.trace_sink = trace_sink
        self.policy = policy or Policy.configured()
        self.campaign_id = campaign_id
        self.session_id = session_id or identifier()

    async def run(
        self,
        question: Question,
        snapshot: Snapshot,
        *,
        conversation_id: str | None = None,
        session_id: str | None = None,
    ) -> Answer:
        started = perf_counter()
        if not conversation_id and question.attempted:
            conversation_id = question.attempted.conversation_id
        trace = Execution(
            run_id=identifier(),
            session_id=session_id or self.session_id,
            conversation_id=conversation_id or identifier(),
            turn_id=identifier(),
            campaign_id=self.campaign_id,
            started_at=now(),
            policy=self.policy.mode,
            limits=(HISTORICAL if self.policy.mode == "observe" else self.policy.limits).model_dump(
                exclude_none=True
            ),
            model=self.provider.model if self.provider else "off",
            provider=getattr(self.provider, "name", "unknown"),
        )
        meter = Meter(trace, self.policy, started)
        progress = Progress()
        live = trace.provider == "deepseek"
        authenticated = trusted(question) and (
            not question.attempted or question.attempted.conversation_id == trace.conversation_id
        )
        if not authenticated:
            question = Question(message=question.message)
        evidence: list[Evidence] = []
        exchanges: list[Exchange] = []
        final = explanation = needs = None
        intent: Intent | None = None
        validated: ValidatedIntent | None = None
        repair: Recovery | None = None
        rejected = False
        dispatched: set[str] = set()

        def refresh() -> None:
            nonlocal validated
            if intent:
                validated = validate_intent(question, intent, evidence)
                trace.validated = bool(validated)
                trace.intent_source = validated.source if validated else None
            meter.reusable = tuple(e.query_id for e in evidence if e.status in USABLE)

        def request_repair(category: str, stage: str) -> None:
            nonlocal repair
            repair = meter.recover(
                category, "proposal_repair" if stage == "proposal" else "schema_repair", stage=stage
            )
            repair.round_number += 1
            meter.repair_note = (
                repair_instruction(validated)
                if validated
                else "Correct the invalid tool schema. Use only the requested, supported filters."
            )

        async def timed_snapshot(work: Callable[[Connection], None]) -> None:
            before = perf_counter()
            op = DBOperation(
                operation_id=f"{trace.run_id}:D{len(trace.operations) + 1}",
                batch=trace.model_calls,
                offset_ms=meter.elapsed(),
            )
            trace.operations.append(op)
            try:
                await snapshot(work)
                op.status = "completed"
            except asyncio.CancelledError:
                op.status = "cancelled"
                raise
            except Exception:
                op.status = "failed"
                raise
            finally:
                op.duration_ms = milliseconds(before)
                trace.db_ms += op.duration_ms

        async def loop() -> Status:
            nonlocal final, explanation, intent, needs, rejected, repair
            if (
                not authenticated
                or (live and not approved(question))
                or RESTRICTED.search(question.message)
                or any(
                    RESTRICTED.search(ctx.scope.category_label or "") for ctx in question.history
                )
            ):
                return "unsupported"
            if self.provider is None:
                return "provider_failure"
            before = perf_counter()
            intent = interpret(question)
            trace.date_source = intent.delta.period.source
            trace.resumed = intent.resumed
            trace.attempted_parent = bool(question.attempted)
            refresh()
            trace.validation_ms += (perf_counter() - before) * 1000
            while True:
                if meter.check("rounds", trace.model_calls + 1):
                    trace.exhausted = "rounds"
                    return "budget_exhausted"
                trace.model_calls += 1
                synthesis = complete(validated, evidence, trace)
                trace.stage = (
                    "synthesis"
                    if synthesis
                    else "proposal_repair"
                    if meter.repair_note
                    else "tool_result_submission"
                    if exchanges
                    else "followup"
                    if question.history or question.pending or question.attempted
                    else "initial"
                )
                begin = perf_counter()
                step = dict(
                    stage=trace.stage,
                    round=trace.model_calls,
                    offset_ms=meter.elapsed(),
                    status="interrupted",
                )
                trace.rounds.append(step)
                try:
                    async with asyncio.timeout(MODEL_TIMEOUT):
                        turn = await self.provider.complete(question, exchanges, DEFINITIONS)
                except (ProviderError, TimeoutError) as exc:
                    trace.input_tokens = trace.output_tokens = None
                    trace.failure = exc.category if isinstance(exc, ProviderError) else "timeout"
                    step["status"] = trace.failure
                    meter.failure(trace.failure)
                    if (
                        trace.failure == "timeout"
                        and trace.attempts
                        and trace.attempts[-1].failure == "cancelled"
                    ):
                        trace.termination = "provider_turn_timeout"
                    if trace.failure in {"campaign", "ui", "input"}:
                        trace.exhausted = trace.failure
                        return "budget_exhausted"
                    if trace.failure == "disclosure":
                        return "unsupported"
                    if synthesis and trace.failure in RECOVERABLE:
                        trace.fallback = True
                        final = "ANSWER"
                        meter.recover(trace.failure, "renderer")
                        return (
                            "empty"
                            if all(e.status == "empty" for e in evidence if e.scope)
                            else "success"
                        )
                    if (
                        intent.pending
                        and intent.pending.needs == "dates"
                        and not intent.draft.dates
                        and trace.failure
                        in {"malformed_response", "truncated", "invalid_arguments"}
                    ):
                        needs = "dates"
                        meter.recover(trace.failure, "local_clarification")
                        return "clarify"
                    return "provider_failure"
                finally:
                    if repair and repair.round_number == trace.model_calls:
                        repair.duration_ms = round(meter.elapsed() - repair.offset_ms, 3)
                    meter.repair_note = None
                    step["duration_ms"] = milliseconds(begin)
                    trace.model_ms += step["duration_ms"]
                step.update(status="response", proposed=len(turn.calls))
                trace.input_tokens = usage(
                    trace.input_tokens, turn.input_tokens, trace.model_calls == 1
                )
                trace.output_tokens = usage(
                    trace.output_tokens, turn.output_tokens, trace.model_calls == 1
                )
                if turn.final:
                    final, explanation = turn.final, turn.explanation
                    status = decision(turn, exchanges)
                    if intent.refusal == "invalid_parameters" and status == "clarify":
                        return "invalid_parameters"
                    if (
                        status in USABLE
                        and intent.draft.metric
                        and not any(
                            e.scope
                            and e.status in USABLE
                            and (
                                intent.draft.metric == "coverage"
                                or e.tool_name != "get_data_coverage"
                            )
                            for e in evidence
                        )
                    ):
                        return "clarify"
                    needs = {"DATES": "dates", "AREA": "area", "PROBLEM": "problem"}.get(final)
                    return status
                if meter.check("tools", len(turn.calls) + len(evidence)):
                    trace.exhausted = "tools"
                    return "budget_exhausted"
                recovery = bool(repair and repair.round_number == trace.model_calls)
                before = perf_counter()
                checked = proposal(intent, question, turn.calls, evidence)
                trace.validation_ms += (perf_counter() - before) * 1000
                if checked.blocked:
                    rejected = True
                    trace.blocked_slot = checked.needs
                    meter.failure("scope_guard", "proposal")
                    if (
                        live
                        and not repair
                        and validated
                        and not any(
                            e.scope and e.tool_name != "get_data_coverage" for e in evidence
                        )
                        and all(c.name in TOOLS and c.name.startswith("get_") for c in turn.calls)
                    ):
                        request_repair("scope_guard", "proposal")
                        continue
                    trace.failure, needs = "scope_guard", checked.needs
                    return checked.blocked
                if live:
                    try:
                        for call in checked.calls:
                            if call.name in TOOLS:
                                TOOLS[call.name][0].model_validate(call.arguments)
                    except ValidationError:
                        rejected = True
                        meter.failure("invalid_parameters", "arguments")
                        if not repair:
                            request_repair("invalid_parameters", "arguments")
                            continue
                        trace.failure = "invalid_parameters"
                        return "invalid_parameters"
                # Rejected batches never executed. A repaired single call may be a
                # subset of one; compare only against previously dispatched plans.
                if progress.repeated(checked.calls, trace):
                    trace.failure = "no_progress"
                    trace.termination = "repeated_invalid_call" if recovery else "repeated_plan"
                    return "provider_failure"
                if recovery:
                    repair.resolved = True
                    rejected = False
                for raw, bound in zip(turn.calls, checked.calls, strict=True):
                    trace.filled_fields.extend(
                        sorted(bound.arguments.keys() - raw.arguments.keys())
                    )
                offset = meter.elapsed()
                trace.tool_calls += len(checked.calls)
                trace.stage = (
                    "entity_resolution"
                    if all(c.name.startswith("resolve_") for c in checked.calls)
                    else "database"
                )
                for call in checked.calls:
                    signature = call.model_dump_json(exclude={"id", "wire_arguments"})
                    if signature in dispatched:
                        trace.repeated_tools += 1
                    dispatched.add(signature)
                try:
                    batch = await dispatch(
                        checked.calls,
                        timed_snapshot,
                        trace.run_id,
                        len(evidence),
                        batch=trace.model_calls,
                    )
                except (asyncio.CancelledError, HTTPException):
                    for call in checked.calls:
                        trace.timeline.append(
                            dict(
                                tool_id=f"{trace.run_id}:T{len(trace.timeline) + 1}",
                                batch=trace.model_calls,
                                tool=call.name
                                if call.name in {t["name"] for t in DEFINITIONS}
                                else "unknown",
                                status="interrupted",
                                offset_ms=offset,
                                tool_ms=None,
                                bytes=None,
                            )
                        )
                    raise
                evidence.extend(batch)
                exchanges.append((turn, batch))
                before = perf_counter()
                blocked = check_resolutions(intent, batch)
                trace.validation_ms += (perf_counter() - before) * 1000
                errors = record_batch(meter, checked.calls, batch, offset, recovery)
                refresh()
                if trace.operations and trace.operations[-1].batch == trace.model_calls:
                    for result in batch:
                        if result.status.startswith("database_") or result.status == "unverified":
                            trace.operations[-1].status = result.status
                if blocked:
                    rejected = True
                    needs = trace.blocked_slot = "area"
                    trace.failure = "scope_guard"
                    return blocked
                for item in batch:
                    if item.status == "budget_exhausted":
                        trace.exhausted = "size"
                    if item.status not in USABLE | {"invalid_parameters"}:
                        return item.status
                if progress.stalled_after(batch, errors):
                    trace.failure = "no_progress"
                    trace.termination = "invalid_without_correction" if errors else "evidence_cycle"
                    return "provider_failure"
                if any(e.status == "invalid_parameters" for e in batch):
                    if repair:
                        return "invalid_parameters"
                    trace.additional_tools += sum(e.status == "invalid_parameters" for e in batch)
                    request_repair("invalid_parameters", "arguments")

        cancelled = False
        token = CURRENT.set(meter)
        try:
            async with asyncio.timeout(self.policy.deadline):
                status = await loop()
        except TimeoutError:
            trace.exhausted = "time"
            status = "budget_exhausted"
        except asyncio.CancelledError:
            # Finish accounting only. Never continue inference or swallow cancellation.
            cancelled = True
            status = "cancelled"
        except HTTPException as exc:
            if exc.status_code != 499:
                raise
            status = "cancelled"
        finally:
            CURRENT.reset(token)
        if status not in USABLE:
            trace.failure = trace.failure or status
        if trace.attempts:
            trace.retries = sum(a.retry for a in trace.attempts)
            trace.successful_responses = sum(a.failure is None for a in trace.attempts)
            trace.failed_requests = len(trace.attempts) - trace.successful_responses
            trace.http_ms = round(sum(a.http_ms for a in trace.attempts), 2)
            trace.returned_model = next(
                (a.returned_model for a in reversed(trace.attempts) if a.returned_model), None
            )
            for field in (
                "input_tokens",
                "output_tokens",
                "cache_hit_tokens",
                "cache_miss_tokens",
                "reasoning_tokens",
                "estimated_usd",
            ):
                values = [getattr(a, field) for a in trace.attempts]
                setattr(trace, field, None if None in values else sum(values))
        elif live:
            trace.input_tokens = trace.output_tokens = trace.cache_hit_tokens = (
                trace.cache_miss_tokens
            ) = 0
            trace.estimated_usd = 0
        trace.verification_ms = round(sum(e.verification_ms or 0 for e in evidence), 2)
        trace.db_ms, trace.model_ms = round(trace.db_ms, 2), round(trace.model_ms, 2)
        trace.validation_ms = round(trace.validation_ms, 3)
        pending = clarification(intent, status, needs, evidence) if intent else None
        if pending:
            final = {"area": "AREA", "dates": "DATES", "problem": "PROBLEM", "limit": "LIMIT"}.get(
                pending.needs, final
            )
        if status in FAILED or status == "cancelled" or trace.failure == "scope_guard":
            meter.failure(trace.failure or status)
        answer = render(
            question, public_evidence(status, evidence), trace, status, final, explanation
        )
        if authenticated:
            commit_reference(answer, question, intent, validated, pending, rejected=rejected)
        for event in trace.recovery:
            if event.strategy in {"renderer", "local_clarification"}:
                event.duration_ms = round(meter.elapsed() - event.offset_ms, 3)
                event.resolved = answer.status == status
            elif not event.duration_ms:
                event.duration_ms = round(meter.elapsed() - event.offset_ms, 3)
        finish_recovery(answer)
        trace.completed_at = now()
        trace.elapsed_ms = round((perf_counter() - started) * 1000, 2)
        meter.check("seconds", (perf_counter() - started))
        trace.termination = (
            trace.outcome
            if trace.fallback and answer.status in USABLE
            else trace.termination or trace.exhausted or trace.failure or answer.status
        )
        trace.grounded = (
            (
                bool(answer.references)
                and all(
                    any(
                        e.query_id == ref.partition("#")[0] and e.status in USABLE for e in evidence
                    )
                    for ref in answer.references
                )
            )
            if answer.status in USABLE
            else not (
                answer.references
                or answer.actions
                or any(e.data and (e.data.items or e.data.stats) for e in answer.evidence)
            )
        )
        trace.overhead_ms = max(0, round(trace.elapsed_ms - trace.db_ms - trace.model_ms, 2))
        if self.trace_sink:
            self.trace_sink(sanitized_trace(answer))
        if cancelled:
            raise asyncio.CancelledError
        return answer


def sanitized_trace(answer: Answer) -> dict:
    return {
        **answer.execution.model_dump(),
        "status": answer.status,
        "clarification_slot": (
            answer.pending.needs
            if answer.execution.outcome == "clarification_required" and answer.pending
            else None
        ),
        "tools": [
            {
                **e.model_dump(
                    include={"tool_name", "status", "db_ms", "verification_ms", "query_id", "batch"}
                ),
                "coverage": e.coverage.status if e.coverage else None,
                "referenced": any(ref.partition("#")[0] == e.query_id for ref in answer.references),
            }
            for e in answer.evidence
        ],
    }
