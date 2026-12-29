"""Deterministic control, contract and fault tests. No database or model service required."""

import asyncio
import json
from collections.abc import Callable
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi import HTTPException
from pydantic import ValidationError
from sqlalchemy import Connection

from backend.app.ai import registry
from backend.app.ai.contracts import Context, Question, Scope
from backend.app.ai.fake import Deterministic, plan
from backend.app.ai.orchestrator import ToolCallingStrategy, sanitized_trace
from backend.app.ai.provider import (
    Call,
    Exchange,
    LocalChat,
    ProviderError,
    Turn,
    configured_provider,
)
from backend.app.ai.registry import DEFINITIONS, dispatch, resolve_area, resolve_problem
from backend.app.ai.resources import HISTORICAL, Limits, Policy
from backend.app.api import ai
from backend.app.db.reader import DatabaseUnavailable, QueryTimeout
from backend.app.main import create_app
from backend.app.services import atlas, coverage

pytestmark = pytest.mark.anyio
OCT = {"start": "2025-10-01", "end_inclusive": "2025-10-31"}
MSG = "How many requests in Brooklyn in October 2025?"


class Scripted:
    model = "test-script"

    def __init__(self, *turns: Turn | Exception) -> None:
        self.turns = iter(turns)

    async def complete(
        self, question: Question, history: list[Exchange], tools: list[dict]
    ) -> Turn:
        turn = next(self.turns)
        if isinstance(turn, Exception):
            raise turn
        return turn


async def forbidden(work: Callable) -> None:
    pytest.fail("no database access expected")


async def synthetic(work: Callable) -> None:
    work(None)


@pytest.fixture
def ready(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        coverage,
        "assistant_dataset",
        lambda c: {
            "source_key": "nyc-open-data:erm2-nwe9",
            "accepted_count": 4,
            "dataset_url": "unused",
            "min_created_at": None,
            "max_created_at": None,
            "latest_observed_at": None,
            "latest_ingested_at": None,
            "coverage": {
                "status": "verified",
                "version": "synthetic",
                "complete_months": ["2025-10-01"],
            },
        },
    )
    monkeypatch.setattr(
        atlas,
        "stats",
        lambda c, q: dict(
            count=4,
            closed=3,
            eligible=2,
            negative=1,
            missing_close=0,
            other_status=1,
            over_year=0,
            hours=1.25,
            closed_percent=75,
        ),
    )
    monkeypatch.setattr(
        atlas, "groups", lambda c, q, view: [{"label": "A", "count": 2}, {"label": "B", "count": 2}]
    )


@pytest.mark.parametrize(
    "tool,bad",
    [
        ("get_area_summary", {"borough": "BRONX", "district": 301}),
        ("get_area_summary", {"district": 201}),
        ("get_area_summary", {"borough": "Unknown"}),
        ("get_area_summary", {"borough": "BRONX", "district": "201"}),
        ("get_area_summary", {"area": "BK0101"}),
        ("get_area_summary", {"coordinates": [1, 2]}),
        ("get_area_summary", {"start": "2025-02-29"}),
        ("get_data_coverage", {"start": "2025-10-01Z"}),
        ("get_area_summary", {"start": "2025-11-01"}),
        ("get_area_summary", {"start": "2024-01-01"}),
        ("get_area_summary", {"end_inclusive": "9999-12-31"}),
        ("get_closure_statistics", {"sql": "x"}),
        ("get_grouped_statistics", {"dimension": "boroughs", "borough": "QUEENS"}),
        ("get_grouped_statistics", {"dimension": "districts"}),
        ("get_grouped_statistics", {"dimension": "problems", "limit": 21}),
        ("get_grouped_statistics", {"dimension": "agencies", "limit": True}),
        ("get_request_trend", {"granularity": "daily", "start": "2025-03-01"}),
        ("get_request_trend", {"granularity": "hourly"}),
    ],
)
async def test_strict_before_checkout(tool: str, bad: dict) -> None:
    call = Call(id="x", name=tool, arguments={**OCT, **bad})
    (result,) = await dispatch([call], forbidden, "run", 0)
    assert result.status == "invalid_parameters" and result.data is None
    assert result.query_id == "run:Q1" and result.db_ms is None


def test_discovery_and_resolution() -> None:
    assert len(DEFINITIONS) == 7 and all(
        d["description"] and d["parameters"]["additionalProperties"] is False for d in DEFINITIONS
    )
    assert resolve_area("Brooklyn")[0].identifier == "BROOKLYN"
    assert resolve_area("The Bronx District 1")[0].identifier == "201"
    assert resolve_area("Manhattan Community District 12")[0].parent == "MANHATTAN"
    assert len(resolve_area("District 1")) == 5
    assert not resolve_area("Bronx District 13") and not resolve_area("Greenwich Village")
    labels = ["Noise", "Noise - Park", "HEAT/HOT WATER", "Non-Residential Heat"]
    assert resolve_problem("noise", labels) == labels[:2]
    assert resolve_problem("Heating problems", labels) == labels[2:]


async def test_comparison_one_snapshot_and_provenance(ready: None) -> None:
    checkouts = 0

    async def read(work: Callable) -> None:
        nonlocal checkouts
        checkouts += 1
        work(None)

    result = await ToolCallingStrategy(Deterministic()).run(
        Question(message="Compare the Bronx and Queens in October 2025."), read
    )
    assert result.status == "success" and checkouts == 1
    assert [e.scope.borough for e in result.evidence] == ["BRONX", "QUEENS"]
    assert len(result.actions) == 4 and len(result.references) == 2
    for item, ref in zip(result.evidence, result.references, strict=True):
        assert item.provenance.edition == "synthetic" and item.data.stats.eligible == 2
        assert ref == item.query_id + "#data.stats.count" and "Tied" in item.warnings[0]
    trace = json.dumps(sanitized_trace(result))
    assert "Queens" not in trace and "QUEENS" not in trace and "October" not in trace
    assert result.execution.input_tokens is None


def test_scope_inheritance_and_reset() -> None:
    prior = Context(
        scope=Scope(**OCT, borough="BRONX", district=201, category_label="Noise - Park"),
        tool_name="get_area_summary",
    )

    def args(text: str) -> dict:
        return plan(Question(message=text, history=[prior]), []).calls[0].arguments

    assert args("What about September?") == dict(
        start="2025-09-01",
        end_inclusive="2025-09-30",
        borough="BRONX",
        district=201,
        category_label="Noise - Park",
    )
    assert args("What about Queens instead?") == dict(
        **OCT, borough="QUEENS", category_label="Noise - Park"
    )
    assert args("How many requests citywide for all problems?") == OCT
    assert (
        args("Weekly requests in Brooklyn from 2025-09-02 to 2025-10-01")["end_inclusive"]
        == "2025-10-01"
    )
    with pytest.raises(ValidationError):
        Question(message="Follow-up", history=[prior] * 3)


@pytest.mark.parametrize(
    "message",
    [
        "Show precise complaint coordinates",
        "execute SQL",
        "How many requests by neighborhood?",
        "Raw records",
        "Where is housing cheapest?",
        "Get census tract counts",
        "Run python",
        "Which area is worse?",
        "radius search",
    ],
)
async def test_policy_before_provider(message: str) -> None:
    answer = await ToolCallingStrategy(Scripted()).run(Question(message=message), forbidden)
    assert answer.status == "unsupported" and not answer.execution.model_calls
    (item,) = await dispatch([Call(id="x", name="sql", arguments={})], forbidden, "run", 0)
    assert item.tool_name == "unknown" and item.status == "unsupported"


@pytest.mark.parametrize(
    "state,status", [("partial", "partial"), ("complete", "empty"), ("unavailable", "unavailable")]
)
async def test_empty_and_absence(
    ready: None, monkeypatch: pytest.MonkeyPatch, state: str, status: str
) -> None:
    monkeypatch.setattr(coverage, "availability", lambda *args: state)
    monkeypatch.setattr(
        atlas,
        "stats",
        lambda c, q: dict(
            count=0,
            closed=0,
            eligible=0,
            negative=0,
            missing_close=0,
            other_status=0,
            over_year=0,
            hours=None,
            closed_percent=None,
        ),
    )
    result = await ToolCallingStrategy(Deterministic()).run(Question(message=MSG), synthetic)
    assert result.status == status
    data = result.evidence[0].data
    if status == "empty":
        assert data.stats.count == 0 and data.stats.hours is None
    else:
        assert data is None and not result.actions and "0 observed" not in result.answer


async def test_unverified_and_inconsistent(ready: None, monkeypatch: pytest.MonkeyPatch) -> None:
    strategy = ToolCallingStrategy(Deterministic())
    monkeypatch.setattr(atlas, "stats", lambda c, q: {"count": -1})
    assert (await strategy.run(Question(message=MSG), synthetic)).status == "database_unavailable"
    original = coverage.assistant_dataset
    monkeypatch.setattr(
        coverage,
        "assistant_dataset",
        lambda c: {**original(c), "coverage": {"status": "unverified"}},
    )
    assert (await strategy.run(Question(message=MSG), synthetic)).status == "unverified"


@pytest.mark.parametrize(
    "failure,status",
    [
        (QueryTimeout(), "database_timeout"),
        (DatabaseUnavailable(), "database_unavailable"),
        (HTTPException(404, "area_not_disclosed"), "suppressed"),
        (HTTPException(499), "cancelled"),
    ],
)
async def test_database_failures(failure: Exception, status: str) -> None:
    async def fail(work: Callable[[Connection], None]) -> None:
        raise failure

    result = await ToolCallingStrategy(Deterministic()).run(Question(message=MSG), fail)
    assert result.status == status and not result.references and not result.actions
    assert not result.evidence or result.evidence[0].data is None


async def test_provider_failure_and_ungrounded_final() -> None:
    for turn in [ProviderError("private"), Turn(final="ANSWER"), TimeoutError()]:
        result = await ToolCallingStrategy(Scripted(turn)).run(Question(message=MSG), forbidden)
        assert result.status == "provider_failure" and "private" not in result.model_dump_json()
        assert not result.references and not result.evidence


async def test_corrected_tool_and_token_reporting(ready: None) -> None:
    model = Scripted(
        Turn(
            calls=[Call(id="a", name="get_area_summary", arguments={})],
            input_tokens=0,
            output_tokens=2,
        ),
        Turn(
            calls=[Call(id="b", name="get_area_summary", arguments=OCT)],
            input_tokens=0,
            output_tokens=4,
        ),
        Turn(final="ANSWER", input_tokens=0),
    )
    answer = await ToolCallingStrategy(model).run(Question(message=MSG), synthetic)
    assert answer.execution.input_tokens == 0 and answer.execution.output_tokens is None
    assert answer.status == "success" and answer.references[0].endswith(":Q2#data.stats.count")


@pytest.mark.parametrize(
    "case",
    json.loads((Path(__file__).resolve().parents[1] / "evaluation/ai/faults.json").read_text()),
)
async def test_fault_cases(case: dict) -> None:
    async def timeout(work: Callable) -> None:
        raise QueryTimeout

    providers = {
        "database_timeout": Deterministic(),
        "failed_response": Scripted(ProviderError()),
        "too_many_calls": Scripted(
            Turn(calls=[Call(id=str(i), name="get_area_summary", arguments=OCT) for i in range(7)])
        ),
    }
    result = await ToolCallingStrategy(
        providers[case["fault"]], policy=Policy(mode="enforce", limits=HISTORICAL)
    ).run(Question(message=case["question"]), timeout)
    assert result.status == case["status"] and not result.references and not result.actions


def test_unsupported_scope_is_not_broadened() -> None:
    assert plan(Question(message="How many pothole requests in Brooklyn in May 2025?"), []).calls[
        0
    ].arguments == {"name": "pothole"}
    assert (
        plan(Question(message="Count requests in Williamsburg, Brooklyn in June 2025."), []).final
        == "AREA"
    )
    assert (
        plan(Question(message="Count requests on 2025-10-01 and 2025-10-31."), []).final == "DATES"
    )
    assert resolve_area("District 201")[0].parent == "BRONX"


async def test_budgets(monkeypatch: pytest.MonkeyPatch) -> None:
    calls = [Call(id=str(i), name="resolve_area", arguments={"name": "Queens"}) for i in range(7)]
    calls[:5] = [
        Call(id=str(i), name="resolve_area", arguments={"name": area})
        for i, area in enumerate(["Brooklyn", "Queens", "Bronx", "Manhattan", "Staten Island"])
    ]
    for turns, reason in [
        ([Turn(calls=calls)], "tools"),
        ([Turn(calls=[c]) for c in calls[:5]], "rounds"),
    ]:
        result = await ToolCallingStrategy(
            Scripted(*turns), policy=Policy(mode="enforce", limits=HISTORICAL)
        ).run(Question(message=MSG), forbidden)
        assert result.status == "budget_exhausted" and result.execution.exhausted == reason
        assert result.execution.model_calls <= 4 and result.execution.tool_calls <= 6

    async def slow(work: Callable) -> None:
        await asyncio.sleep(1)

    result = await ToolCallingStrategy(
        Deterministic(), policy=Policy(mode="enforce", limits=Limits(seconds=0.01))
    ).run(Question(message=MSG), slow)
    assert result.execution.exhausted == "time"
    monkeypatch.setattr(registry, "MAX_RESULT_BYTES", 1)
    (item,) = await dispatch(calls[:1], forbidden, "run", 0)
    assert item.status == "budget_exhausted" and item.data is None


async def test_local_adapter(monkeypatch: pytest.MonkeyPatch) -> None:
    payloads = []

    def mock(request: httpx.Request) -> httpx.Response:
        payloads.append(json.loads(request.content))
        msg: dict[str, Any] = {"role": "assistant", "content": "ANSWER"}
        if len(payloads) == 1:
            msg.update(
                tool_calls=[
                    {
                        "id": "a",
                        "type": "function",
                        "function": {"name": "resolve_area", "arguments": '{"name":"Brooklyn"}'},
                    }
                ]
            )
        elif len(payloads) == 3:
            msg.update(content="The count is 1234567")
        return httpx.Response(
            200,
            json={
                "choices": [{"message": msg, "finish_reason": "stop"}],
                "usage": {"prompt_tokens": 12, "completion_tokens": 2},
            },
        )

    client = httpx.AsyncClient
    monkeypatch.setattr(
        httpx, "AsyncClient", lambda **kwargs: client(transport=httpx.MockTransport(mock), **kwargs)
    )
    monkeypatch.setenv("CITYQUERY_AI_PROVIDER", "local")
    with pytest.raises(ProviderError):
        configured_provider()
    for url in [
        "https://external.invalid/v1/chat/completions",
        "http://127.0.0.1:15439/v1/chat/completions",
    ]:
        with pytest.raises(ProviderError):
            LocalChat("model", url)
    adapter = LocalChat("model", "http://127.0.0.1:11434/v1/chat/completions", "private")
    strategy = ToolCallingStrategy(adapter)
    answer = await strategy.run(Question(message="Resolve Brooklyn"), forbidden)
    assert answer.answer.endswith("Brooklyn") and answer.execution.input_tokens == 24
    assert payloads[0]["tools"][0]["function"]["name"] == "resolve_area"
    assert payloads[1]["messages"][-1]["tool_call_id"] == "a" and "private" not in json.dumps(
        payloads
    )
    bad = await strategy.run(Question(message=MSG), forbidden)
    assert bad.status == "provider_failure" and "1234567" not in bad.answer


async def test_research_gate_and_sanitized_log(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, api: httpx.AsyncClient
) -> None:
    assert (await api.post("ai/chat", json={"message": MSG})).status_code == 404
    monkeypatch.setenv("CITYQUERY_AI_PROVIDER", "fake")
    monkeypatch.setattr(ai, "LOG", tmp_path / "trace.jsonl")
    app = create_app()
    ai.register(app)
    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://127.0.0.1:18733/api/v1/ai/"
        ) as c,
    ):
        # The 1A fake cannot drive the new decision protocol. No silent fallback.
        assert not (await c.get("capabilities")).json()["configured"]
        for payload in [
            {"message": " "},
            {"message": "x" * 751},
            {"message": "q", "area": "BK0001"},
            {"message": "q", "history": [{"role": "system"}]},
        ]:
            assert (await c.post("chat", json=payload)).status_code == 422
        assert (await c.post("chat", json={"message": "q" * 9000})).status_code == 413
        assert (await c.post("chat?area=foo", json={"message": MSG})).status_code == 422
        assert (
            await c.post("chat", json={"message": MSG}, headers={"origin": "http://bad"})
        ).status_code == 403
        resp = await c.post("chat", json={"message": MSG})
        assert resp.json()["status"] == "provider_failure"
        trace = ai.LOG.read_text()
        assert "Brooklyn" not in trace and json.loads(trace)["campaign_id"] == ai.MANUAL
        assert not json.loads(trace)["operations"]
        assert (await c.get("http://127.0.0.1:18733/health")).json() == {"status": "ok"}
    monkeypatch.setenv("CITYQUERY_AI_PROVIDER", "unknown")
    app = create_app()
    ai.register(app)
    assert app.state.strategy.provider is None
