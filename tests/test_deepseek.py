"""No live networking or real credentials: only HTTPX MockTransport and synthetic rows."""

import asyncio
import json
import os
import secrets
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path

import httpx
import pytest

from backend.app.ai import billing, orchestrator
from backend.app.ai.contracts import Context, Question, Scope
from backend.app.ai.deepseek import DeepSeek
from backend.app.ai.orchestrator import ToolCallingStrategy, sanitized_trace
from backend.app.ai.provider import LiveError, configured_provider
from backend.app.ai.registry import DEFINITIONS, resolve_area
from backend.app.ai.resources import Limits, Policy
from evaluation.ai.campaign import assess, normalized, prerequisite
from evaluation.ai.evaluate import Recorder, grounded
from tests.test_ai import MSG, OCT, forbidden, synthetic
from tests.test_ai import ready as ready

pytestmark = pytest.mark.anyio
MODEL = "deepseek-flash"
USAGE = {
    "prompt_tokens": 24,
    "completion_tokens": 12,
    "prompt_cache_hit_tokens": 4,
    "prompt_cache_miss_tokens": 20,
}


@pytest.fixture(autouse=True)
def isolate(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(billing, "LEDGER", tmp_path / "cost.jsonl")
    monkeypatch.setenv("DEEPSEEK_API_KEY", secrets.token_hex(24))
    monkeypatch.setenv("CITYQUERY_AI_PROVIDER", "deepseek")
    monkeypatch.setenv("CITYQUERY_AI_MODEL", MODEL)
    monkeypatch.setenv("CITYQUERY_AI_APPROVED", "deepseek-aggregate-only")
    monkeypatch.delenv("CITYQUERY_AI_URL", raising=False)
    monkeypatch.setenv("CITYQUERY_AI_RESOURCE_POLICY", "observe")
    monkeypatch.delenv("CITYQUERY_AI_RESOURCE_LIMITS", raising=False)


def adapter(handler: Callable) -> DeepSeek:
    return DeepSeek(MODEL, transport=httpx.MockTransport(handler))


def tool(ident: str, name: str = "get_area_summary", /, **args: object) -> dict:
    return {
        "id": ident,
        "type": "function",
        "function": {"name": name, "arguments": json.dumps(args)},
    }


def response(
    *calls: dict,
    text: str | None = None,
    finish: str | None = None,
    usage: dict | None = USAGE,
    model: str = MODEL,
) -> httpx.Response:
    msg = dict(role="assistant", content=text, reasoning_content="hidden-do-not-replay")
    if calls:
        msg["tool_calls"] = list(calls)
    choice = dict(message=msg, finish_reason=finish or ("tool_calls" if calls else "stop"))
    return httpx.Response(200, json={"model": model, "choices": [choice], "usage": usage})


def test_config(monkeypatch: pytest.MonkeyPatch) -> None:
    assert configured_provider().model == configured_provider(evaluation=True).model == MODEL
    assert Policy.configured().mode == "observe"
    for key, value, code in [
        ("CITYQUERY_AI_MODEL", "unknown", "invalid_model"),
        ("CITYQUERY_AI_APPROVED", "", "approval"),
        ("CITYQUERY_AI_URL", "http://example.invalid", "approval"),
        ("DEEPSEEK_API_KEY", "", "missing_key"),
    ]:
        with monkeypatch.context() as m:
            m.setenv(key, value)
            with pytest.raises(LiveError, match=code):
                configured_provider()


@pytest.mark.usefixtures("ready")
async def test_protocol_scope_signature_comparison_and_usage() -> None:
    payloads = []
    checked_out = False
    checkouts = 0
    calls = [tool("id1", borough="BRONX", **OCT), tool("id2", borough="QUEENS", **OCT)]

    async def snapshot(work: Callable) -> None:
        nonlocal checkouts, checked_out
        checkouts += 1
        checked_out = True
        work(None)
        checked_out = False

    def handler(request: httpx.Request) -> httpx.Response:
        assert not checked_out
        assert str(request.url) == "https://api.deepseek.com/chat/completions"
        assert request.method == "POST"
        assert request.headers["Authorization"] == "Bearer " + os.environ["DEEPSEEK_API_KEY"]
        payloads.append(json.loads(request.content))
        if len(payloads) == 1:
            return response(*calls, text="Comparing.")
        if len(payloads) == 2:
            return response(text="ANSWER\n两个地区的请求量相同。")
        return response(text="DATES")

    observer = Recorder(adapter(handler))
    strategy = ToolCallingStrategy(observer)
    q = Question(message="请比较2025年10月Bronx和Queens的投诉情况。")
    answer = await strategy.run(q, snapshot)
    assert checkouts == 1 and answer.status == "success" and grounded(answer)
    assert "观测到 4 条请求" in answer.answer and answer.interpretation == "两个地区的请求量相同。"
    assert answer.execution.explanation_source == "validated_model"
    trace = answer.execution
    assert trace.model_calls == trace.tool_calls == 2
    assert trace.provider == "deepseek" and trace.model == trace.returned_model == MODEL
    assert trace.input_tokens == 48 and trace.output_tokens == 24
    assert trace.cache_hit_tokens == 8 and trace.cache_miss_tokens == 40
    assert trace.estimated_usd > 0 and trace.attempts[0].finish_reason == "tool_calls"
    follow = Question(message="那上个月呢？", history=answer.history)
    assert (await strategy.run(follow, forbidden)).status == "clarify"
    first, second, last = payloads
    assert first["model"] == MODEL and first["stream"] is False
    assert first["temperature"] == 0 and first["max_tokens"] == 768
    assert first["thinking"] == {"type": "disabled"} and first["tool_choice"] == "auto"
    assert first["tools"] == [{"type": "function", "function": d} for d in DEFINITIONS]
    messages = second["messages"]
    assert [m["role"] for m in messages] == ["system", "user", "assistant", "tool", "tool"]
    assert messages[2] == {"role": "assistant", "content": "Comparing.", "tool_calls": calls}
    assert [m["tool_call_id"] for m in messages[-2:]] == ["id1", "id2"]
    assert json.loads(messages[3]["content"])["query_id"] == "Q1"
    assert json.loads(messages[4]["content"])["data"]["stats"]["count"] == 4
    assert json.loads(last["messages"][1]["content"])["history"][1]["scope"]["borough"] == "QUEENS"
    for forbidden_text in (
        "proof",
        "hidden-do-not-replay",
        "db_ms",
        "verification_ms",
        "synthetic",
        "provenance",
        trace.run_id,
        os.environ["DEEPSEEK_API_KEY"],
    ):
        assert forbidden_text not in json.dumps(payloads)
    assert "QUEENS" not in json.dumps(sanitized_trace(answer))
    follow.history[-1].scope.category_label = "untrusted label"
    assert (await strategy.run(follow, forbidden)).status == "unsupported"
    assert len(payloads) == 3


@pytest.mark.usefixtures("ready")
async def test_invalid_schema_then_repair_and_false_explanation() -> None:
    responses = iter(
        [
            response(tool("bad", district=201, borough="BROOKLYN", **OCT)),
            response(tool("good", borough="BROOKLYN", **OCT)),
            response(text="ANSWER\n999,999 requests <script>alert(1)</script>"),
        ]
    )
    planner = ToolCallingStrategy(adapter(lambda _: next(responses)))
    answer = await planner.run(Question(message=MSG), synthetic)
    assert len(answer.evidence) == 1 and answer.evidence[0].status == "success"
    assert answer.execution.recovery[0].strategy == "schema_repair"
    assert answer.execution.tool_calls == len(answer.execution.operations) == 1
    assert answer.execution.explanation_source == "renderer"
    assert "999,999 requests" not in answer.model_dump_json()
    assert "4 observed" in answer.answer and grounded(answer)


@pytest.mark.parametrize("bad", ["[1]", "not json", '{"n":NaN}', '{"a":1,"a":2}', "null"])
async def test_reject_bad_json(bad: str) -> None:
    call = tool("c")
    call["function"]["arguments"] = bad
    result = await ToolCallingStrategy(adapter(lambda _: response(call))).run(
        Question(message=MSG), forbidden
    )
    assert result.execution.failure == "invalid_arguments" and result.status == "provider_failure"
    assert not result.evidence


@pytest.mark.parametrize(
    "reply,category",
    [
        (response(tool("d"), tool("d")), "duplicate_id"),
        (response(text="ANSWER", finish="length"), "truncated"),
        (response(text="ANSWER", model="other"), "model_mismatch"),
        (response(text="ANSWER", usage={"prompt_tokens": -1}), "malformed_usage"),
        (response(text="arbitrary claims"), "malformed_response"),
        (response(tool("x"), finish="stop"), "malformed_response"),
        (httpx.Response(200, content=b"!"), "malformed_response"),
        (httpx.Response(200, content=b"x" * 32769), "response_size"),
        (httpx.Response(302, headers={"Location": "https://example.invalid"}), "http_error"),
    ],
)
async def test_malformed_or_redirect(reply: httpx.Response, category: str) -> None:
    result = await ToolCallingStrategy(adapter(lambda _: reply)).run(
        Question(message=MSG), forbidden
    )
    assert result.execution.failure == category and result.status == "provider_failure"
    attempts = 2 if category in {"duplicate_id", "truncated", "malformed_response"} else 1
    assert len(result.execution.attempts) == attempts
    assert all(a.failure == category for a in result.execution.attempts)
    assert not result.evidence


async def test_unknown_tool_and_cross_round_duplicate() -> None:
    result = await ToolCallingStrategy(adapter(lambda _: response(tool("x", "web_search")))).run(
        Question(message=MSG), forbidden
    )
    assert result.status == "unsupported" and result.evidence[0].tool_name == "unknown"
    turn = response(tool("x", "resolve_area", name="Queens"))
    result = await ToolCallingStrategy(adapter(lambda _: turn)).run(
        Question(message=MSG), forbidden
    )
    assert result.execution.failure == "duplicate_id" and result.execution.tool_calls == 1


@pytest.mark.parametrize(
    "code,category",
    [
        (401, "authentication"),
        (402, "balance"),
        (404, "invalid_model"),
        (429, "rate_limit"),
        (500, "server_error"),
        (503, "transient"),
    ],
)
async def test_no_fallback_redacted_and_billed(code: int, category: str) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(code, text=request.headers["Authorization"])

    result = await ToolCallingStrategy(adapter(handler)).run(Question(message=MSG), forbidden)
    assert result.status == "provider_failure" and result.execution.failure == category
    assert result.execution.provider == "deepseek" and result.execution.input_tokens is None
    retries = int(code in {500, 503})
    assert result.execution.estimated_usd is None and result.execution.retries == retries
    assert len(billing.LEDGER.read_text().splitlines()) == 2 * (1 + retries)
    assert (
        os.environ["DEEPSEEK_API_KEY"] not in result.model_dump_json() + billing.LEDGER.read_text()
    )


async def test_timeout_retry_reservations_and_missing_usage() -> None:
    def fail(_: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("redacted")

    def connect(_: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("redacted")

    result = await ToolCallingStrategy(adapter(fail)).run(Question(message=MSG), forbidden)
    assert result.execution.failure == "timeout" and result.execution.retries == 1
    result = await ToolCallingStrategy(
        adapter(connect),
        policy=Policy(mode="enforce", limits=Limits(requests=1)),
        campaign_id="retry",
    ).run(Question(message=MSG), forbidden)
    assert result.status == "budget_exhausted" and result.execution.exhausted == "campaign"
    assert len(result.execution.attempts) == 1
    result = await ToolCallingStrategy(adapter(lambda _: response(text="DATES", usage=None))).run(
        Question(message=MSG), forbidden
    )
    assert result.execution.cache_hit_tokens is None and result.execution.input_tokens is None
    assert result.execution.attempts[0].reserved_usd == 0
    assert result.execution.attempts[0].hypothetical_usd > 0
    assert len(billing.LEDGER.read_text().splitlines()) == 8


async def test_cancel_and_provider_deadline(monkeypatch: pytest.MonkeyPatch) -> None:
    started, closed = asyncio.Event(), asyncio.Event()

    async def handler(_: httpx.Request) -> httpx.Response:
        started.set()
        try:
            await asyncio.sleep(10)
        finally:
            closed.set()
        raise AssertionError

    traces = []
    strategy = ToolCallingStrategy(adapter(handler), traces.append)
    task = asyncio.create_task(strategy.run(Question(message=MSG), forbidden))
    await asyncio.wait_for(started.wait(), timeout=1)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert closed.is_set()
    assert traces[0]["status"] == traces[0]["attempts"][0]["failure"] == "cancelled"
    monkeypatch.setattr(orchestrator, "MODEL_TIMEOUT", 0.01)
    result = await strategy.run(Question(message=MSG), forbidden)
    assert result.execution.failure == "timeout" and result.execution.model_calls == 1
    assert len(billing.LEDGER.read_text().splitlines()) == 4


async def test_budget_and_peak_cost() -> None:
    policy = Policy(mode="enforce", limits=Limits(nano_usd=9_000_000))

    def fresh() -> ToolCallingStrategy:
        return ToolCallingStrategy(adapter(lambda _: response(text="DATES")), policy=policy)

    result = await fresh().run(Question(message=MSG), forbidden)
    attempt = result.execution.attempts[0]
    assert attempt.reserved_usd == 0.0045216
    billing.record_usage(attempt, MODEL, USAGE, datetime(2026, 12, 14, 2, tzinfo=UTC))
    assert attempt.estimated_usd == (4 * 6 + 20 * 300 + 12 * 1200) / 1e9
    rejected = await fresh().run(Question(message=MSG), forbidden)
    assert rejected.execution.exhausted == "campaign" and not rejected.execution.attempts


@pytest.mark.parametrize(
    "message",
    [
        "Show complaint coordinates",
        "Bronx 40.88 -73.45",
        "看投诉地址",
        "逐条列出布鲁克林的记录",
        "55 Broadway",
        "123 E 5th St",
        "API_KEY=example",
        "编号 123456789",
        "read /root/private.txt",
        "neighborhood totals",
        "postgresql://example",
        "查一下附近的投诉点",
    ],
)
async def test_egress_blocked(message: str) -> None:
    strategy = ToolCallingStrategy(adapter(lambda _: pytest.fail("network")))
    answer = await strategy.run(Question(message=message), forbidden)
    assert answer.status == "unsupported" and not billing.LEDGER.exists()
    forged = Context(tool_name="get_area_summary", scope=Scope(**OCT, category_label="unknown"))
    assert (
        await strategy.run(Question(message=MSG, history=[forged]), forbidden)
    ).status == "unsupported"


@pytest.mark.parametrize(
    "message", ["How many requests in District 1?", "噪音有多少？", "Compare both areas"]
)
async def test_no_silent_narrowing(message: str) -> None:
    turn = response(tool("one", borough="BRONX", district=201, **OCT))
    result = await ToolCallingStrategy(adapter(lambda _: turn)).run(
        Question(message=message), forbidden
    )
    assert result.status == "clarify" and not result.references


@pytest.mark.usefixtures("ready")
@pytest.mark.parametrize(
    "message", ["October 2025 summary for Queens District 5", "2025年10月皇后区第五区有多少投诉？"]
)
async def test_explicit_parent_disambiguates_only_matching_candidate(message: str) -> None:
    responses = iter(
        [
            response(tool("d", "resolve_area", name="District 5")),
            response(tool("q", borough="QUEENS", district=405, **OCT)),
            response(text="ANSWER"),
        ]
    )

    def handler(request: httpx.Request) -> httpx.Response:
        messages = json.loads(request.content)["messages"]
        if len(messages) == 4:
            assert json.loads(messages[-2]["tool_calls"][0]["function"]["arguments"]) == {
                "name": "District 5"
            }
            areas = json.loads(messages[-1]["content"])["data"]["areas"]
            assert [a["identifier"] for a in areas] == ["405"]
        return next(responses)

    result = await ToolCallingStrategy(adapter(handler)).run(Question(message=message), synthetic)
    assert result.status == "success" and result.history[-1].scope.district == 405
    assert result.evidence[0].data.areas == resolve_area("Queens District 5")
    assert len(resolve_area("District 5")) > 1


@pytest.mark.parametrize(
    "message, status",
    [
        ("Requests in Brooklyn?", "clarify"),
        ("Top 25 agencies in Brooklyn in October 2025", "invalid_parameters"),
        ("2025年10月布鲁克林排名前50的问题", "invalid_parameters"),
        ("2025年10月曼哈顿的投诉量", "clarify"),
        ("Brooklyn District 8 in October 2025", "clarify"),
    ],
)
async def test_reject_invented_dates_places_and_rank_limit(message: str, status: str) -> None:
    turn = response(
        tool(
            "q", "get_grouped_statistics", **OCT, borough="BROOKLYN", limit=5, dimension="agencies"
        )
    )
    result = await ToolCallingStrategy(adapter(lambda _: turn)).run(
        Question(message=message), forbidden
    )
    assert result.status == status and result.execution.failure == "scope_guard"


@pytest.mark.usefixtures("ready")
async def test_no_unrequested_period_change() -> None:
    responses = iter(
        [
            response(tool("a", borough="BROOKLYN", **OCT)),
            response(text="ANSWER"),
            response(
                tool(
                    "b",
                    "get_grouped_statistics",
                    start="2025-04-01",
                    end_inclusive="2025-04-30",
                    dimension="problems",
                    borough="BROOKLYN",
                )
            ),
            response(text="DATES"),
        ]
    )
    strategy = ToolCallingStrategy(adapter(lambda _: next(responses)))
    prior = await strategy.run(Question(message=MSG), synthetic)
    answer = await strategy.run(
        Question(message="What led the ranking there?", history=prior.history), forbidden
    )
    assert answer.status == "clarify" and not answer.references


@pytest.mark.usefixtures("ready")
async def test_parallel_resolver_grading_checks_the_right_candidates(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    possible = ["Noise", "Noise - Park"]
    monkeypatch.setattr("backend.app.ai.registry.dictionary", lambda _: possible)
    turn = response(
        tool("p", "resolve_problem", name="Noise"), tool("a", "resolve_area", name="Queens")
    )
    observer = Recorder(adapter(lambda _: turn))
    answer = await ToolCallingStrategy(observer).run(
        Question(message="Noise in Queens?"), synthetic
    )
    spec = {"tool": "resolve_problem", "name": "noise", "status": "ambiguous_problem"}
    grade = assess(answer, spec, [{"labels": possible}], observer.calls, False)
    assert grade["pass"] and grade["parameters"] and not grade["exact_path"]
    assert not assess(answer, spec, [{"labels": ["Other"]}], observer.calls, False)["pass"]


async def test_frozen_scoring_does_not_credit_missing_answers(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("evaluation.ai.campaign.PRIVATE", tmp_path)
    with pytest.raises(SystemExit, match="Missing smoke"):
        prerequisite("original", MODEL, "test")
    spec = {"tool": "get_area_summary", "dates": list(OCT.values()), "borough": "BROOKLYN"}
    truth = [
        {
            "scope": Scope(**OCT, borough="BROOKLYN").model_dump(),
            "stats": {"count": 1},
            "coverage": "complete",
        }
    ]
    result = await ToolCallingStrategy(adapter(lambda _: httpx.Response(401))).run(
        Question(message=MSG), forbidden
    )
    grade = assess(result, spec, truth, [], True)
    assert not any(grade[k] for k in ("pass", "numerical", "scope", "temporal", "inheritance"))
    assert normalized(
        [("resolve_area", {"name": "Brooklyn"}), ("get_area_summary", OCT)], spec
    ) == [("get_area_summary", OCT)]
