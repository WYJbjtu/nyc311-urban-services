"""All transport here is mocked. Never open the real usage journal or run the live evaluator."""

import asyncio
import json
import os
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import httpx
import pytest
from fastapi import FastAPI, HTTPException, Request

from backend.app.ai import billing
from backend.app.ai.contracts import Question
from backend.app.ai.decisions import Ask
from backend.app.ai.orchestrator import ToolCallingStrategy, sanitized_trace
from backend.app.ai.provider import Call, LiveError, Turn
from backend.app.ai.resources import Limits, Policy
from backend.app.api import ai
from backend.app.db.reader import Reader
from backend.app.schemas.query import Parameters
from evaluation.ai.resources_report import dist, shadow
from tests.test_ai import MSG, OCT, Scripted, forbidden, synthetic
from tests.test_ai import ready as ready
from tests.test_deepseek import USAGE, adapter, response, tool
from tests.test_deepseek import isolate as isolate

pytestmark = [pytest.mark.anyio, pytest.mark.usefixtures("isolate")]


def log() -> list[dict]:
    return [json.loads(row) for row in billing.LEDGER.read_bytes().splitlines()]


def test_percentiles_keep_real_zero_and_omit_missing() -> None:
    sample = dist([*range(20), None])
    assert sample == dict(n=20, min=0, median=9.5, p90=17, p95=18, max=19, mean=9.5, sum=190)
    assert dist([None]) == {"n": 0}


@pytest.mark.usefixtures("ready")
async def test_manual_review_trace_is_correlated_and_minimal(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    responses = iter(
        [
            response(text="DATES"),
            httpx.Response(503),
            response(tool("private-id", borough="BROOKLYN", **OCT)),
            response(text="ANSWER"),
        ]
    )
    monkeypatch.setattr(ai, "configured_provider", lambda: adapter(lambda _: next(responses)))
    monkeypatch.setattr(ai, "LOG", tmp_path / "review.jsonl")
    app = FastAPI()
    ai.register(app)
    # Archived slot protocol must remain reproducible, but is no longer registered.
    service = ToolCallingStrategy(app.state.strategy.provider, ai.log_trace, campaign_id=ai.MANUAL)
    first = await service.run(Question(message="Count requests in Brooklyn"), forbidden)
    assert first.pending.needs == "dates"
    second = await service.run(
        Question(message="October 2025", pending=first.pending),
        synthetic,
        conversation_id=first.execution.conversation_id,
    )
    assert second.execution.outcome == "recovered_success"
    raw = ai.LOG.read_text()
    one, two = map(json.loads, raw.splitlines())
    assert one["clarification_slot"] == "dates" and two["resumed"] and not two["clarification_slot"]
    assert one["turn_id"] != two["turn_id"] and one["conversation_id"] == two["conversation_id"]
    assert one["session_id"] == two["session_id"] and two["termination"] == "success"
    assert two["policy"] == "observe" and two["recovery"][0]["resolved"]
    assert two["campaign_id"] == ai.MANUAL and {x["campaign_id"] for x in log()} == {ai.MANUAL}
    assert two["tools"][0]["referenced"] and two["tools"][0]["coverage"] == "complete"
    assert two["tools"][0]["query_id"] in two["published_ids"]
    assert len(two["attempts"]) == 3 and two["model_calls"] == 2 and two["tool_calls"] == 1
    assert not (tmp_path / "offline-ui.jsonl").exists()
    assert all(
        value not in raw
        for value in (
            "Brooklyn",
            "BROOKLYN",
            "October",
            "private-id",
            "hidden-do-not-replay",
            first.pending.proof,
            second.answer,
            os.environ["DEEPSEEK_API_KEY"],
        )
    )


async def test_disconnect_waits_through_middleware_and_finishes_accounting(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    started = asyncio.Event()

    async def blocked(request: httpx.Request) -> httpx.Response:
        started.set()
        await asyncio.Event().wait()
        pytest.fail("should have cancelled the in-flight request")

    monkeypatch.setattr(ai, "configured_provider", lambda: adapter(blocked))
    monkeypatch.setattr(ai, "LOG", tmp_path / "review.jsonl")
    app = FastAPI()
    ai.register(app)
    body = [Ask(message=MSG).model_dump_json().encode()]

    async def receive() -> dict:
        if body:
            return {"type": "http.request", "body": body.pop(), "more_body": False}
        await started.wait()
        await asyncio.sleep(0)  # The receive path is not an immediate queue poll.
        return {"type": "http.disconnect"}

    request = Request(
        {"type": "http", "app": app, "headers": [(b"content-type", b"application/json")]}, receive
    )
    with pytest.raises(HTTPException) as err:
        await asyncio.wait_for(ai.chat(request, Reader(None), Parameters()), 2)
    assert err.value.status_code == 499
    trace = json.loads(ai.LOG.read_bytes())
    assert trace["outcome"] == "cancelled" and not trace["published_ids"]
    assert trace["attempts"][0]["failure"] == "cancelled" and len(trace["attempts"]) == 1
    assert [e["event"] for e in log()] == ["start", "finish"]
    assert not app.state.ai_slots.locked()


def test_modes(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("CITYQUERY_AI_RESOURCE_POLICY")
    assert Policy.configured().deadline is None
    monkeypatch.setenv("CITYQUERY_AI_RESOURCE_POLICY", "SHADOW")
    assert Policy.configured().mode == "shadow"
    monkeypatch.setenv("CITYQUERY_AI_RESOURCE_POLICY", "enforce")
    for invalid in ("{}", '{"tools":-1}', '{"bad":4}', "not json"):
        monkeypatch.setenv("CITYQUERY_AI_RESOURCE_LIMITS", invalid)
        with pytest.raises(LiveError):
            Policy.configured()
    monkeypatch.setenv("CITYQUERY_AI_RESOURCE_LIMITS", '{"seconds":3}')
    assert Policy.configured().deadline == 3


@pytest.mark.parametrize("mode", ["observe", "shadow"])
async def test_useful_progress_beyond_both_old_thresholds(mode: str) -> None:
    steps = iter(
        [
            response(
                *[tool(f"external_{n}", "resolve_area", name=f"Bronx District {n}") for n in group]
            )
            for group in [[1, 2], [3], [4], [5], [6, 7]]
        ]
        + [response(text="ANSWER")]
    )
    policy = Policy(
        mode=mode, limits=Limits(rounds=4, tools=6, seconds=0.00001, requests=1, nano_usd=10)
    )
    answer = await ToolCallingStrategy(adapter(lambda _: next(steps)), policy=policy).run(
        Question(message="Resolve area Bronx"), forbidden
    )
    x = answer.execution
    assert answer.status == "success" and (x.model_calls, x.tool_calls) == (6, 7)
    assert len(x.timeline) == 7 and len(x.attempts) == 6 and len(x.rounds) == 6
    assert {c["kind"] for c in x.crossings} == (
        {"rounds", "tools"}
        if mode == "observe"
        else {"rounds", "tools", "requests", "nano_usd", "seconds"}
    )
    assert next(c for c in x.crossings if c["kind"] == "rounds")["round"] == 5
    assert len({row["request_id"] for row in log()}) == 6 and all(
        not a.reserved_usd for a in x.attempts
    )
    assert [t["evidence_id"] for t in x.timeline] == [e.query_id for e in answer.evidence]
    events = shadow([dict(case="sample", trace=sanitized_trace(answer), **{"pass": True})])[
        "events"
    ]
    crossing = next(e for e in events if e["kind"] == "rounds")
    assert crossing["later_request_cost"] == sum(a.estimated_usd for a in x.attempts[4:])
    assert crossing["remaining_ms"] >= 0
    raw = json.dumps(sanitized_trace(answer)) + billing.LEDGER.read_text()
    assert all(
        secret not in raw
        for secret in ("Bronx", "external_", "hidden-do-not-replay", os.environ["DEEPSEEK_API_KEY"])
    )


async def test_restart_high_consumption_and_unknown_price(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    old = tmp_path / "phase1a2-reservations.jsonl"
    old.write_bytes(b"historical bytes\n")
    prior = b'{"event":"start","campaign_id":"local-ui","hypothetical_usd":1}\n' * 220
    billing.LEDGER.write_bytes(prior)
    monkeypatch.delitem(billing.PRICES, "deepseek-flash")
    for _ in range(2):
        fresh = ToolCallingStrategy(
            adapter(
                lambda _: response(
                    text="DATES",
                    usage={**USAGE, "completion_tokens_details": {"reasoning_tokens": 3}},
                )
            )
        )
        answer = await fresh.run(Question(message=MSG), forbidden)
        x = answer.execution
        assert x.input_tokens == 24 and x.reasoning_tokens == 3 and x.estimated_usd is None
        assert not x.exhausted and x.policy == "observe"
    assert old.read_bytes() == b"historical bytes\n" and billing.LEDGER.read_bytes().startswith(
        prior
    )
    assert len(log()) == 224


async def test_concurrent_usage_journal_and_atomic_enforcement() -> None:
    def worker(_: int) -> str:
        policy = Policy(mode="enforce", limits=Limits(requests=4))
        planner = ToolCallingStrategy(adapter(lambda _: response(text="DATES")), policy=policy)
        return asyncio.run(planner.run(Question(message=MSG), forbidden)).status

    with ThreadPoolExecutor(max_workers=6) as pool:
        statuses = list(pool.map(worker, range(13)))
    assert statuses.count("clarify") == 4 and statuses.count("budget_exhausted") == 9
    rows = log()
    assert len(rows) == 8
    assert {r["request_id"] for r in rows if r["event"] == "start"} == {
        r["request_id"] for r in rows if r["event"] == "finish"
    }


@pytest.mark.parametrize(
    "names,reason",
    [
        (("Bronx", "Bronx"), "repeated_plan"),
        (("Bronx", "Queens", "Bronx"), "repeated_plan"),
        (("Bronx", "BX", "The Bronx"), "evidence_cycle"),
    ],
)
async def test_nonprogress(names: tuple[str, ...], reason: str) -> None:
    turns = [
        Turn(calls=[Call(name="resolve_area", id=str(i), arguments={"name": name})])
        for i, name in enumerate(names)
    ]
    result = await ToolCallingStrategy(Scripted(*turns)).run(Question(message=MSG), forbidden)
    assert result.execution.failure == "no_progress" and result.execution.termination == reason
    assert not result.history and not result.references


@pytest.mark.parametrize("repeat", [True, False])
async def test_invalid_retry_does_not_cycle(repeat: bool) -> None:
    calls = [
        Turn(calls=[Call(name="get_area_summary", id=str(i), arguments={**OCT, "extra": value})])
        for i, value in enumerate((1, 1 if repeat else 2))
    ]
    result = await ToolCallingStrategy(Scripted(*calls)).run(Question(message=MSG), forbidden)
    assert result.execution.termination == (
        "repeated_invalid_call" if repeat else "invalid_without_correction"
    )
    assert result.execution.recovery_attempts == 1 and not result.history


@pytest.mark.usefixtures("ready")
async def test_correlated_session_and_unknown_retry_usage() -> None:
    responses = iter(
        [
            httpx.Response(502),
            response(tool("id", **OCT, borough="BROOKLYN")),
            response(text="ANSWER"),
        ]
    )
    strategy = ToolCallingStrategy(adapter(lambda _: next(responses)), campaign_id="test")
    reply = await strategy.run(Question(message=MSG), synthetic, conversation_id="c" * 32)
    x = reply.execution
    assert reply.status == "success" and x.grounded and len(x.operations) == 1
    assert x.operations[0].operation_id == x.timeline[0]["operation_id"]
    assert x.model_calls == 2 and [a.round_number for a in x.attempts] == [1, 1, 2]
    assert x.successful_responses == 2 and x.failed_requests == 1 and x.retries == 1
    assert x.estimated_usd is x.input_tokens is None
    assert {r["campaign_id"] for r in log()} == {"test"} and x.conversation_id == "c" * 32


@pytest.mark.parametrize(
    "reply,termination",
    [
        (
            httpx.Response(400, json={"error": {"code": "context_length_exceeded"}}),
            "context_window",
        ),
        (response(tool("a"), finish="length"), "truncated"),
    ],
)
async def test_distinct_transport_termination(reply: httpx.Response, termination: str) -> None:
    result = await ToolCallingStrategy(adapter(lambda _: reply)).run(
        Question(message=MSG), forbidden
    )
    expected = 2 if termination == "truncated" else 1
    assert (
        result.execution.termination == termination and result.execution.failed_requests == expected
    )
    assert not result.evidence and len(log()) == 2 * expected
