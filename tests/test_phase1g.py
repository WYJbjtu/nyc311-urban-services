"""Synthetic protocol and product parity checks. No inference or database access."""

import asyncio
import json
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path

import httpx
import pytest
from fastapi import FastAPI
from pydantic import ValidationError

from backend.app.ai import billing
from backend.app.ai.contracts import Attempt, Question
from backend.app.ai.decisions import Ask, Brief, Context
from backend.app.ai.deepseek import EFFORTS, DeepSeek, matches
from backend.app.ai.orchestrator import ToolCallingStrategy
from backend.app.ai.provider import LiveError, Turn, configured_provider
from backend.app.api import ai
from tests.test_ai import MSG, OCT
from tests.test_ai import ready as ready
from tests.test_ai import synthetic as native_snapshot
from tests.test_analyst import synthetic as synthetic
from tests.test_deepseek import MODEL, USAGE, response, tool
from tests.test_deepseek import isolate as isolate

pytestmark = [pytest.mark.anyio, pytest.mark.usefixtures("isolate")]
PRO = "deepseek-v4-pro"


def test_response_ids_match_current_documented_builds_only() -> None:
    assert matches(MODEL, "DeepSeek-V4.1-Flash-1214") and matches(PRO, "DeepSeek-V4-Pro-0813")
    assert not matches(PRO, MODEL) and not matches(MODEL, "DeepSeek-V4.1-Flash-1017")


@pytest.mark.parametrize("name", [MODEL, PRO])
@pytest.mark.parametrize("effort", sorted(EFFORTS))
def test_configuration_and_frozen_product_parity(
    monkeypatch: pytest.MonkeyPatch, name: str, effort: str
) -> None:
    monkeypatch.setenv("CITYQUERY_AI_MODEL", name)
    monkeypatch.setenv("CITYQUERY_AI_REASONING", effort)
    provider = configured_provider()
    assert isinstance(provider, DeepSeek) and (provider.model, provider.reasoning) == (name, effort)
    base = Brief(question=MSG, context=Context(), evidence=[], objectives=["volume"]).payload(name)
    wire = provider.configure(base, None, "run")
    if effort == "disabled":
        assert wire == base
    else:
        expected = json.loads(base)
        expected.pop("temperature")
        expected.pop("max_tokens")
        assert json.loads(wire) == {
            **expected,
            "thinking": {"type": "enabled"},
            "reasoning_effort": effort,
        }


@pytest.mark.parametrize("value", ["", "on", "HIGH", "auto", "unsupported"])
def test_invalid_reasoning_disables_inference(monkeypatch: pytest.MonkeyPatch, value: str) -> None:
    monkeypatch.setenv("CITYQUERY_AI_REASONING", value)
    app = FastAPI()
    ai.register(app)
    assert (
        app.state.configuration_error == "invalid_reasoning" and app.state.strategy.provider is None
    )


@pytest.mark.usefixtures("ready")
async def test_native_continuations_are_private_and_exact() -> None:
    observed = []
    calls = [tool("one", borough="BRONX", **OCT), tool("two", borough="QUEENS", **OCT)]
    calls[0]["function"]["arguments"] = "  " + calls[0]["function"]["arguments"] + " "
    responses = iter([response(*calls, text=None), response(text="ANSWER")])

    def handler(req: httpx.Request) -> httpx.Response:
        observed.append(json.loads(req.content))
        return next(responses)

    transport = httpx.MockTransport(handler)
    traces = []
    model = DeepSeek(MODEL, reasoning="high", transport=transport)
    strategy = ToolCallingStrategy(model, traces.append)
    result = await strategy.run(
        Question(message="Compare Bronx and Queens in October 2025."), native_snapshot
    )
    assert result.status == "success"
    first, second = observed
    assert "reasoning_content" not in json.dumps(first)
    assert second["tool_choice"] == "auto" and "temperature" not in second
    previous = second["messages"][2]
    assert previous["reasoning_content"] == "hidden-do-not-replay" and previous["content"] is None
    assert previous["tool_calls"] == calls
    assert [m["tool_call_id"] for m in second["messages"][3:]] == ["one", "two"]
    for text in (result.model_dump_json(), json.dumps(traces), billing.LEDGER.read_text()):
        assert "hidden-do-not-replay" not in text and "reasoning_content" not in text


def test_native_replay_requires_all_continuations_from_same_run() -> None:
    client = DeepSeek(MODEL, reasoning="high")
    turns = [Turn(calls=[dict(id=i, name="resolve_area", arguments={})]) for i in ("a", "b")]
    history = [(turn, []) for turn in turns]
    body = json.dumps(
        dict(temperature=0, max_tokens=768, messages=[{"role": "assistant"}] * 2)
    ).encode()
    for i, turn in enumerate(turns):
        with pytest.raises(LiveError, match="missing_continuation"):
            client.configure(body, history, "session")
        turn._continuation = ("session", MODEL, f"private-{i}")
        assert "private-" not in str(turn) and "private-" not in turn.model_dump_json()
    data = json.loads(client.configure(body, history, "session"))
    assert [m["reasoning_content"] for m in data["messages"]] == ["private-0", "private-1"]
    with pytest.raises(LiveError, match="missing_continuation"):
        client.configure(body, history, "other")
    with pytest.raises(ValidationError):
        Turn(final="ANSWER", reasoning_content="forbidden")


async def test_product_rebuilds_brief_and_only_exposes_usage(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, synthetic: Callable
) -> None:
    requests = []
    decisions = iter(
        [
            dict(goals=["volume"], queries=[{}]),
            dict(goals=["volume"], sources=["E1"], answer="Observed [E1.total]."),
        ]
    )

    def handler(req: httpx.Request) -> httpx.Response:
        requests.append(json.loads(req.content))
        msg = {
            "role": "assistant",
            "reasoning_content": "private-sentinel" * 3000,
            "content": json.dumps(next(decisions)),
        }
        usage = {**USAGE, "completion_tokens_details": {"reasoning_tokens": 7}, "total_tokens": 36}
        return httpx.Response(
            200,
            json=dict(model=PRO, usage=usage, choices=[dict(finish_reason="stop", message=msg)]),
        )

    provider = DeepSeek(PRO, reasoning="high", transport=httpx.MockTransport(handler))
    monkeypatch.setattr(ai, "configured_provider", lambda: provider)
    monkeypatch.setattr(ai, "LOG", tmp_path / "runs.jsonl")
    app = FastAPI()
    ai.register(app)
    result = await app.state.strategy.run(
        Ask(message="Review the historical request total"), synthetic
    )
    x = result.execution
    assert result.status == "success" and x.reasoning == "high" and x.model == PRO
    assert (x.model_calls, x.tool_calls, x.input_tokens, x.output_tokens, x.reasoning_tokens) == (
        2,
        1,
        48,
        24,
        14,
    )
    for req in requests:
        assert [m["role"] for m in req["messages"]] == ["system", "user"]
        assert "tools" not in req and req["response_format"] == {"type": "json_object"}
    assert json.loads(requests[-1]["messages"][1]["content"])["evidence"][0]["total"] == 10
    for text in (
        json.dumps(requests),
        result.model_dump_json(),
        ai.LOG.read_text(),
        billing.LEDGER.read_text(),
    ):
        assert "private-sentinel" not in text and "reasoning_content" not in text
    for line in billing.LEDGER.read_text().splitlines():
        assert json.loads(line)["reasoning"] == "high"


def test_adaptive_approval_is_narrow_and_manual_configuration_wins(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("CITYQUERY_AI_MODEL", "adaptive")
    monkeypatch.delenv("CITYQUERY_AI_REASONING", raising=False)
    base = DeepSeek.from_environment(evaluation=False)
    assert base.adaptive
    for text, expected in [
        ("Compare two boroughs in May", MODEL),
        ("如何设计实验排除混杂因素？", PRO),
        ("Propose a falsifiable hypothesis.", PRO),
        ("Are these independent random samples?", PRO),
        ("Compare statistical categories by month.", MODEL),
        ("No chart. What is this percentage?", MODEL),
    ]:
        brief = Brief(question=text, context=Context(), evidence=[], objectives=[])
        picked = base.for_question(text)
        assert picked.model == expected and picked.approved_profile(brief)
        assert not DeepSeek(expected, reasoning="low").approved_profile(brief)
        assert not picked.approved_profile(Question(message=MSG))
    with pytest.raises(LiveError):
        DeepSeek.from_environment(evaluation=True)
    monkeypatch.setenv("CITYQUERY_AI_REASONING", "max")
    with pytest.raises(LiveError):
        DeepSeek.from_environment(evaluation=False)
    monkeypatch.setenv("CITYQUERY_AI_MODEL", MODEL)
    manual = DeepSeek.from_environment(evaluation=False)
    assert manual.for_question("Study design and causal inference") is manual
    assert manual.reasoning == "max" and not manual.adaptive


async def test_adaptive_concurrent_turns_keep_separate_models_and_receipts(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, synthetic: Callable
) -> None:
    monkeypatch.setenv("CITYQUERY_AI_MODEL", "adaptive")
    monkeypatch.delenv("CITYQUERY_AI_REASONING", raising=False)
    model = DeepSeek.from_environment(evaluation=False)
    seen = []

    async def handler(req: httpx.Request) -> httpx.Response:
        body = json.loads(req.content)
        data = json.loads(body["messages"][1]["content"])
        await asyncio.sleep(0)
        seen.append((data["question"], body["model"], body["thinking"]["type"]))
        if body["model"] == PRO:
            choice = dict(goals=["discussion"], answer="The design needs a comparison group.")
        elif not data["evidence"]:
            choice = dict(goals=["volume"], queries=[{}])
        else:
            choice = dict(goals=["volume"], sources=["E1"], answer="Observed [E1.total].")
        return response(text=json.dumps(choice), model=body["model"])

    model.transport = httpx.MockTransport(handler)
    monkeypatch.setattr(ai, "configured_provider", lambda: model)
    monkeypatch.setattr(ai, "LOG", tmp_path / "adaptive.jsonl")
    app = FastAPI()
    ai.register(app)
    strategy = app.state.strategy
    simple, study = "Review the historical request total", "Discuss a research design."
    fast, slow = await asyncio.gather(
        *(strategy.run(Ask(message=q), synthetic) for q in (simple, study))
    )
    assert [fast.execution.model, slow.execution.model] == [MODEL, PRO]
    assert fast.execution.reasoning == "disabled" and slow.execution.reasoning == "high"
    assert seen.count((simple, MODEL, "disabled")) == 2 and seen.count((study, PRO, "enabled")) == 1
    for line in billing.LEDGER.read_text().splitlines():
        receipt = json.loads(line)
        x = fast.execution if receipt["run_id"] == fast.execution.run_id else slow.execution
        assert (receipt["model"], receipt["reasoning"]) == (x.model, x.reasoning)
    assert strategy.provider.model == MODEL


def test_cost_includes_thinking_exactly_once() -> None:
    attempt = Attempt(
        request_id="a",
        round_number=1,
        started_at="x",
        offset_ms=0,
        estimated_input=9,
        retry=False,
        pricing_version="v",
    )
    instant = datetime(2026, 12, 18, 2, tzinfo=UTC)
    usage = {
        **USAGE,
        "prompt_tokens_details": {"cached_tokens": 4},
        "completion_tokens_details": {"reasoning_tokens": 10},
    }
    billing.record_usage(attempt, PRO, usage, instant)
    assert attempt.estimated_usd == (4 * 44 + 20 * 1320 + 12 * 3960) / 1e9
    billing.record_usage(attempt, PRO, usage, instant.replace(hour=11))
    assert attempt.estimated_usd == (4 * 44 + 20 * 1320 + 12 * 3960) / 2e9
    for bad in (
        {"completion_tokens_details": {"reasoning_tokens": 13}},
        {"prompt_cache_hit_tokens": 3},
        {"total_tokens": 46},
    ):
        with pytest.raises(LiveError, match="malformed_usage"):
            billing.record_usage(attempt, PRO, {**usage, **bad}, instant)
