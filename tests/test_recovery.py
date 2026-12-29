"""Independent recovery tests. MockTransport, synthetic snapshots and temporary ledgers only."""

import asyncio
import json
import os
from collections.abc import Callable

import httpx
import pytest

from backend.app.ai import billing, deepseek
from backend.app.ai.boundary import sign, trusted
from backend.app.ai.contracts import Answer, Context, Question, Scope
from backend.app.ai.orchestrator import ToolCallingStrategy, sanitized_trace
from backend.app.ai.provider import messages
from backend.app.db.reader import QueryTimeout
from backend.app.services import coverage
from evaluation.ai import recovery_v2 as evaluator
from evaluation.ai.oracle import VERSION
from tests.test_ai import MSG, OCT, forbidden, synthetic
from tests.test_ai import ready as ready
from tests.test_deepseek import adapter, response, tool
from tests.test_deepseek import isolate as isolate

pytestmark = [pytest.mark.anyio, pytest.mark.usefixtures("isolate", "ready", "verified")]
BK = dict(**OCT, borough="BROOKLYN")
SEPT = dict(start="2025-09-01", end_inclusive="2025-09-30", borough="BROOKLYN")


@pytest.fixture
def verified(ready: None, monkeypatch: pytest.MonkeyPatch) -> None:
    original = coverage.assistant_dataset

    def dataset(c: object) -> dict:
        d = original(c)
        d["coverage"].update(
            version=VERSION, complete_months=[f"2025-{m:02}-01" for m in range(1, 11)]
        )
        return d

    monkeypatch.setattr(coverage, "assistant_dataset", dataset)
    monkeypatch.setattr(
        "backend.app.ai.registry.dictionary",
        lambda _: ["Noise", "Noise - Park", "Illegal Parking", "Graffiti"],
    )


def follow(message: str, prev: Answer) -> Question:
    return Question(
        message=message, history=prev.history, pending=prev.pending, attempted=prev.attempted
    )


def scripted(
    *sequence: httpx.Response | Exception, requests: list | None = None
) -> ToolCallingStrategy:
    steps = iter(sequence)

    def handle(request: httpx.Request) -> httpx.Response:
        if requests is not None:
            requests.append(json.loads(request.content))
        item = next(steps, None)
        assert item is not None, "unexpected HTTP attempt"
        if isinstance(item, Exception):
            raise item
        return item

    return ToolCallingStrategy(evaluator.Observer(adapter(handle)))


def summary(ident: str = "s", **args: object) -> httpx.Response:
    return response(tool(ident, **(args or BK)))


def previous(text: str, scope: dict, tool_name: str, **opts: object) -> Question:
    ctx = Context(scope=Scope(**scope), tool_name=tool_name, **opts)
    ctx.proof = sign([ctx], 0)
    return Question(message=text, history=[ctx])


async def test_fault_matrix() -> None:
    """Expected results, terminal states and legitimate work are specified before each run."""
    records = {}

    async def run(
        case: str,
        stage: str,
        steps: list,
        *,
        q: Question | None = None,
        expected: str = "recovered_success",
        db: int = 1,
        tools: int = 1,
        extra: int = 1,
        scope: dict | None = BK,
        timeout: bool = False,
    ) -> Answer:
        requests = []
        planner = scripted(*steps, requests=requests)
        calls = 0

        async def snapshot(work: Callable) -> None:
            nonlocal calls
            calls += 1
            if timeout:
                raise QueryTimeout
            work(None)

        question = q or Question(message=MSG)
        result = await planner.run(question, snapshot)
        x = result.execution
        assert x.outcome == expected and x.failure_stage == stage, (
            case,
            x.outcome,
            x.failure_stage,
        )
        assert calls == db == len(x.operations) and x.tool_calls == tools and x.repeated_tools == 0
        assert x.additional_http == extra and x.additional_tools == 0
        assert len(x.attempts) == len(steps) == len(requests)
        assert x.grounded and evaluator.consistent(question, result)
        assert all(r["type"] == "function" for payload in requests for r in payload["tools"])
        assert all("hidden-do-not-replay" not in json.dumps(p) for p in requests)
        assert len({e.query_id for e in result.evidence}) == len(result.evidence)
        if expected.endswith("_success"):
            assert (
                result.status == "success"
                and result.references
                and not result.pending
                and not result.attempted
            )
            assert result.history[-1].scope == Scope(**scope)
            assert result.evidence[-1].scope == result.history[-1].scope
            assert all(e.query_id.startswith(x.run_id + ":") for e in result.evidence)
            assert all((e.batch, e.call_id) in planner.provider.calls for e in result.evidence)
            if result.history[-1].tool_name == "get_area_summary":
                assert result.evidence[-1].data.stats.count == 4 and (
                    "4 observed" in result.answer or "4 条" in result.answer
                )
        else:
            assert (
                result.history == question.history
                and not result.references
                and not result.actions
                and not result.interpretation
            )
            assert not any(e.data and (e.data.stats or e.data.items) for e in result.evidence)
        if x.fallback:
            assert expected == "degraded_success" and not result.interpretation
            assert x.reused_tools == tools and x.recovery[-1].resolved
            assert all(r.split("#")[0] in x.recovery[-1].reused_evidence for r in result.references)
        records[case] = dict(
            stage=stage,
            outcome=x.outcome,
            recovery=[r.strategy for r in x.recovery],
            http=len(x.attempts),
            additional_http=x.additional_http,
            tools=x.tool_calls,
            additional_tools=x.additional_tools,
            db=calls,
            duplicates=x.repeated_tools,
            state_correct=True,
            grounded=x.grounded,
            elapsed_ms=x.elapsed_ms,
            recovery_ms=x.recovery_ms,
        )
        return result

    done = response(text="ANSWER")
    await run("temporary_connect", "initial", [httpx.ConnectError("private"), summary(), done])
    await run("temporary_read", "initial", [httpx.ReadError("private"), summary(), done])
    await run(
        "short_rate_limit",
        "initial",
        [httpx.Response(429, headers={"Retry-After": "0"}), summary(), done],
    )
    await run("server_503", "initial", [httpx.Response(503), summary(), done])
    await run("bad_envelope", "initial", [httpx.Response(200, content=b"!"), summary(), done])
    bad = tool("bad", **BK)
    bad["function"]["arguments"] = '{"borough":"BROOKLYN"'
    await run("broken_arguments", "initial", [response(bad), summary(), done])
    await run("truncation", "initial", [response(bad, finish="length"), summary(), done])
    await run(
        "invalid_schema",
        "arguments",
        [response(tool("bad", **BK, not_a_field=True)), summary(), done],
    )
    await run("one_conflict", "proposal", [summary(**{**BK, "borough": "QUEENS"}), summary(), done])
    await run(
        "repeated_conflict",
        "proposal",
        [summary("a", **{**BK, "borough": "QUEENS"}), summary("b", **{**BK, "borough": "QUEENS"})],
        expected="clarification_required",
        db=0,
        tools=0,
    )
    await run(
        "permanent_auth",
        "initial",
        [httpx.Response(401)],
        expected="failed",
        db=0,
        tools=0,
        extra=0,
    )
    await run(
        "repeated_protocol",
        "initial",
        [response(text="wrong"), response(text="wrong")],
        expected="failed",
        db=0,
        tools=0,
    )
    lookup = response(tool("a", "resolve_area", name="Brooklyn"))
    await run(
        "resolver_submission",
        "tool_result_submission",
        [lookup, httpx.Response(502), summary(), done],
        tools=2,
    )
    await run(
        "incomplete_after_resolution",
        "tool_result_submission",
        [lookup, httpx.ReadTimeout("private"), httpx.ReadTimeout("private")],
        expected="failed",
        db=0,
        tools=1,
    )
    await run("db_timeout", "database", [summary()], expected="failed", extra=0, timeout=True)
    await run(
        "dictionary_timeout",
        "entity_resolution",
        [response(tool("p", "resolve_problem", name="graffiti"))],
        q=Question(message="Count graffiti requests in Brooklyn in October 2025"),
        expected="failed",
        extra=0,
        timeout=True,
    )
    await run(
        "submission_retry", "synthesis", [summary(), httpx.RemoteProtocolError("private"), done]
    )
    await run("synthesis_protocol", "synthesis", [summary(), response(text="wrong"), done])
    await run(
        "brooklyn",
        "synthesis",
        [summary(), httpx.ReadTimeout("private")],
        expected="degraded_success",
        extra=0,
    )
    await run(
        "synthesis_exhausted",
        "synthesis",
        [summary(), httpx.Response(502), httpx.Response(503)],
        expected="degraded_success",
    )
    await run(
        "synthesis_permanent",
        "synthesis",
        [summary(), httpx.Response(402)],
        expected="failed",
        extra=0,
    )
    await run(
        "no_progress",
        "tool_result_submission",
        [lookup, response(tool("b", "resolve_area", name="Brooklyn"))],
        expected="failed",
        extra=0,
        tools=1,
        db=0,
    )
    malformed = await run(
        "f18",
        "initial",
        [response(text="unparseable"), response(text="invalid")],
        q=Question(message="上个月纽约市有多少条请求？"),
        expected="clarification_required",
        db=0,
        tools=0,
    )
    assert malformed.pending.needs == "dates" and trusted(follow("2025年5月", malformed))
    # Reproduce the two observed conflict classes, not speculative original raw arguments.
    old = dict(borough="BRONX", district=209, start="2025-02-18", end_inclusive="2025-02-23")
    new = {**old, "district": 204}
    trend = tool("t", "get_request_trend", granularity="daily", **new)
    q = previous(
        "还是这个时间段，换成布朗克斯第四区。", old, "get_request_trend", granularity="daily"
    )
    row = await run(
        "f03",
        "proposal",
        [
            response(tool("resolve", "resolve_area", name="District 4")),
            response(tool("s", **new), trend),
            response(trend),
            done,
        ],
        q=q,
        tools=2,
        scope=new,
    )
    assert row.history[-1].granularity == "daily" and row.execution.reused_tools == 1
    june = dict(borough="BRONX", district=202, start="2025-06-01", end_inclusive="2025-06-30")
    q = previous(
        "同一时期，这个区有多少条请求？不分类。",
        june,
        "get_grouped_statistics",
        dimension="problems",
        limit=3,
    )
    await run(
        "hu03", "proposal", [summary(**{**june, **OCT}), summary(**june), done], q=q, scope=june
    )
    parent = await run(
        "permanent_connect",
        "initial",
        [httpx.ConnectError("private"), httpx.ConnectError("private")],
        expected="failed",
        tools=0,
        db=0,
    )
    assert (
        not parent.history
        and parent.attempted
        and parent.attempted.intent.places[0].borough == "BROOKLYN"
    )
    child = await run(
        "month",
        "followup",
        [httpx.ConnectError("private"), httpx.ConnectError("private")],
        q=follow("What about September?", parent),
        expected="failed",
        tools=0,
        db=0,
    )
    assert child.attempted.intent.dates.start == SEPT["start"] and not child.history
    metric = await run(
        "metric",
        "followup",
        [
            httpx.Response(200, content=b"!"),
            response(tool("t", "get_grouped_statistics", dimension="problems", limit=5, **SEPT)),
            done,
        ],
        q=follow("Which problem categories were most common during that month?", child),
        scope=SEPT,
    )
    assert metric.history[-1].limit == 5 and metric.execution.attempted_parent
    assert len(billing.LEDGER.read_bytes().splitlines()) == 2 * sum(
        v["http"] for v in records.values()
    )
    if os.getenv("CITYQUERY_RECORD_RECOVERY") == "1":
        from evaluation.ai.phase1a4 import PRIVATE, save

        save(PRIVATE / "phase1a5/faults.json", dict(mock_only=True, results=records))


@pytest.mark.parametrize(
    "reply",
    [
        httpx.Response(200, json={}),
        httpx.Response(200, json={"choices": []}),
        response(tool("bad id", **BK)),
        response(tool("z"), tool("z")),
        response(text="ANSWER", finish="surprise"),
        response(text="not a disposition"),
    ],
)
async def test_correction_never_replays_broken_envelope(reply: httpx.Response) -> None:
    requests = []
    result = await scripted(reply, summary(), response(text="ANSWER"), requests=requests).run(
        Question(message=MSG), synthetic
    )
    assert result.execution.outcome == "recovered_success"
    assert [m["role"] for m in requests[1]["messages"]] == ["system", "user"]
    assert "not a disposition" not in json.dumps(requests)
    assert result.execution.additional_http == 1 and len(result.execution.operations) == 1
    assert result.execution.additional_input == 24 and result.execution.additional_output == 12
    assert result.execution.additional_usd == result.execution.attempts[1].estimated_usd


@pytest.mark.parametrize(
    "code,headers",
    [
        (429, {"Retry-After": "99"}),
        (503, {"Retry-After": "bogus"}),
        (401, {}),
        (402, {}),
        (403, {}),
        (400, {}),
        (422, {}),
    ],
)
async def test_no_retry_when_not_authorized_or_wait_cannot_be_honored(
    code: int, headers: dict
) -> None:
    result = await scripted(httpx.Response(code, headers=headers)).run(
        Question(message=MSG), forbidden
    )
    assert result.status == "provider_failure" and result.execution.additional_http == 0
    assert result.execution.attempts[0].estimated_usd is None


@pytest.mark.parametrize("reason", ["transport", "protocol", "database", "synthesis"])
async def test_failed_reference_not_a_commit_and_precedes_older_success(reason: str) -> None:
    older = await scripted(summary(**{**BK, "borough": "QUEENS"}), response(text="ANSWER")).run(
        Question(message="Count Queens requests in October 2025"), synthetic
    )

    async def broken(work: Callable) -> None:
        raise QueryTimeout

    steps = {
        "transport": [httpx.ConnectError("x")] * 2,
        "protocol": [response(text="bad")] * 2,
        "database": [summary()],
        "synthesis": [summary(), httpx.Response(401)],
    }
    result = await scripted(*steps[reason]).run(
        follow("Count Brooklyn requests in October 2025.", older),
        broken if reason == "database" else synthetic,
    )
    assert (
        result.history == older.history
        and result.attempted
        and not result.evidence
        and not result.pending
    )
    assert (
        result.attempted.intent.places[0].borough == "BROOKLYN"
        and result.attempted.turn_id == result.execution.turn_id
    )
    unsupported = await scripted().run(follow("How much is rent?", result), forbidden)
    assert unsupported.attempted == result.attempted
    q = follow("What about September?", unsupported)
    raw = json.dumps(messages(q, []))
    assert "BROOKLYN" in raw and "QUEENS" not in raw
    assert not any(
        s in raw for s in ("proof", result.attempted.turn_id, result.attempted.conversation_id)
    )
    valid = await scripted(summary(**SEPT), response(text="ANSWER")).run(q, synthetic)
    assert (
        valid.history[-1].scope == Scope(**SEPT)
        and not valid.attempted
        and valid.execution.attempted_parent
    )
    alt = await scripted(summary(**{**SEPT, "borough": "BRONX"}), response(text="ANSWER")).run(
        follow("Now Bronx in September 2025", result), synthetic
    )
    assert alt.history[-1].scope.borough == "BRONX"
    place, date, turn = [q.model_copy(deep=True) for _ in range(3)]
    place.attempted.intent.places[0].borough = "BRONX"
    date.attempted.intent.dates.start = "2025-01-01"
    turn.attempted.turn_id = "e" * 32
    for forged in (place, date, turn):
        assert (
            not trusted(forged)
            and (await scripted().run(forged, forbidden)).status == "unsupported"
        )
    assert (await scripted().run(q, forbidden, conversation_id="d" * 32)).status == "unsupported"
    assert not trusted(q.model_copy(update={"history": []}))
    assert "BROOKLYN" not in json.dumps(sanitized_trace(result))


@pytest.mark.parametrize("kind", ["summary", "ranking", "trend", "closure", "comparison"])
async def test_complete_synthesis_fallback_preserves_verified_ids(kind: str) -> None:
    commands = {
        "summary": (MSG, [tool("a", **BK)]),
        "ranking": (
            "Top 2 agencies in Brooklyn in October 2025",
            [tool("a", "get_grouped_statistics", dimension="agencies", limit=2, **BK)],
        ),
        "trend": (
            "Monthly requests in Brooklyn in October 2025",
            [tool("a", "get_request_trend", granularity="monthly", **BK)],
        ),
        "closure": (
            "Median closure time for Brooklyn in October 2025",
            [tool("a", "get_closure_statistics", **BK)],
        ),
        "comparison": (
            "Compare Brooklyn and Queens in October 2025",
            [tool("a", **BK), tool("b", borough="QUEENS", **OCT)],
        ),
    }
    message, calls = commands[kind]
    planner = scripted(response(*calls), httpx.ReadTimeout("redacted"))
    result = await planner.run(Question(message=message), synthetic)
    x = result.execution
    assert x.outcome == "degraded_success" and x.fallback and x.original_failure == "timeout"
    assert len(x.operations) == 1 and len(result.evidence) == len(result.references) == len(calls)
    assert x.reused_tools == len(calls) and x.repeated_tools == x.additional_tools == 0
    assert x.published_ids == [ref.split("#")[0] for ref in result.references]
    assert len({r.batch for r in result.evidence}) == 1 and not result.interpretation
    assert all(
        e.provenance.edition == VERSION and e.coverage.status == "complete" for e in result.evidence
    )
    assert all(t["operation_id"] == x.operations[0].operation_id for t in x.timeline)
    if kind == "closure":
        assert "1.25" in result.answer and "eligible" in result.answer
    if kind == "ranking":
        assert [i.count for i in result.evidence[0].data.items] == [2, 2]
    if kind == "comparison":
        assert {h.scope.borough for h in result.history} == {"BROOKLYN", "QUEENS"}


async def test_incomplete_comparison_or_partial_evidence_cannot_degrade(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    q = Question(message="Compare Brooklyn and Queens in October 2025")
    result = await scripted(
        summary(), httpx.ReadTimeout("private"), httpx.ReadTimeout("private")
    ).run(q, forbidden)
    assert (
        result.status == "provider_failure"
        and not result.attempted
        and not result.evidence
        and not result.history
    )
    assert result.pending.needs == "area" and not result.execution.fallback
    monkeypatch.setattr(coverage, "availability", lambda *args: "partial")
    failed = await scripted(
        summary(), httpx.ReadTimeout("private"), httpx.ReadTimeout("private")
    ).run(Question(message=MSG), synthetic)
    assert (
        failed.status == "provider_failure"
        and not failed.execution.fallback
        and not failed.evidence
    )
    assert (
        not failed.history
        and not failed.references
        and failed.execution.timeline[0]["status"] == "partial"
    )


async def test_paired_failure_requires_specific_referent_or_both() -> None:
    parent = await scripted(
        httpx.Response(200, content=b"!"), httpx.Response(200, content=b"!")
    ).run(Question(message="Compare Brooklyn and Queens in October 2025"), forbidden)
    assert len(parent.attempted.intent.places) == 2
    singular = await scripted(summary()).run(follow("What was the count there?", parent), forbidden)
    assert (
        singular.status == "clarify" and singular.pending.needs == "area" and not singular.attempted
    )
    both = await scripted(
        response(tool("a", **SEPT), tool("b", **{**SEPT, "borough": "QUEENS"})),
        response(text="ANSWER"),
    ).run(follow("Compare both areas in September", parent), synthetic)
    assert (
        both.status == "success" and len(both.history) == 2 and len(both.execution.operations) == 1
    )


async def test_cancel_retry_never_publishes_after_abort(monkeypatch: pytest.MonkeyPatch) -> None:
    waiting = asyncio.Event()

    async def backoff(delay: float) -> None:
        assert 1 <= delay <= 1.11
        waiting.set()
        await asyncio.Event().wait()

    monkeypatch.setattr(deepseek.asyncio, "sleep", backoff)
    planner = scripted(httpx.Response(429, headers={"Retry-After": "1"}))
    traces = []
    planner.trace_sink = traces.append
    task = asyncio.create_task(planner.run(Question(message=MSG), forbidden))
    await asyncio.wait_for(waiting.wait(), 1)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert traces[0]["outcome"] == "cancelled" and not traces[0]["attempted_retained"]
    assert len(traces[0]["attempts"]) == 1 and len(billing.LEDGER.read_bytes().splitlines()) == 2
    assert not traces[0]["published_ids"] and not traces[0]["additional_http"]


async def test_unresolved_attempt_is_not_an_older_success() -> None:
    first = await scripted(summary(), response(text="ANSWER")).run(Question(message=MSG), synthetic)
    q = follow("Count requests in Queens and the Bronx in October 2025", first)
    failed = await scripted(httpx.Response(401)).run(q, forbidden)
    assert (
        not failed.attempted and failed.pending.needs == "area" and failed.history == first.history
    )
    later = await scripted(summary(**SEPT)).run(
        follow("How many requests in September?", failed), forbidden
    )
    assert later.status == "clarify" and not later.evidence and later.pending.needs == "area"
    changed = follow("Count requests in Queens in September 2025", later)
    valid = await scripted(summary(**{**SEPT, "borough": "QUEENS"}), response(text="ANSWER")).run(
        changed, synthetic
    )
    assert valid.history[-1].scope.borough == "QUEENS" and not valid.pending


async def test_compound_metric_never_falls_back_to_just_one_result() -> None:
    q = Question(message="Show the total and a daily trend for Brooklyn in October 2025")
    result = await scripted(summary()).run(q, forbidden)
    assert (
        result.status == "clarify"
        and result.pending.needs == "metric"
        and not result.execution.fallback
    )


async def test_cancellation_preserves_original_context_for_follow_up() -> None:
    first = await scripted(summary(), response(text="ANSWER")).run(Question(message=MSG), synthetic)
    from fastapi import HTTPException

    async def cancel(work: Callable) -> None:
        raise HTTPException(499)

    result = await scripted(summary(borough="QUEENS", **OCT)).run(
        follow("Switch to Queens", first), cancel
    )
    assert result.status == "cancelled" and result.history == first.history and not result.attempted
    assert not result.evidence and not result.actions and not result.references
    next_turn = await scripted(summary(**SEPT), response(text="ANSWER")).run(
        follow("What about September?", result), synthetic
    )
    assert next_turn.history[-1].scope == Scope(**SEPT)


async def test_grade_degraded_only_if_complete_and_correct() -> None:
    q = Question(message=MSG)
    planner = scripted(summary(), httpx.ReadTimeout("timeout"))
    result = await planner.run(q, synthetic)
    spec = {"tool": "get_area_summary", "dates": list(OCT.values()), "borough": "BROOKLYN"}
    truth = [
        dict(
            scope=Scope(**BK).model_dump(),
            coverage="complete",
            stats={"count": 4},
            items=[["A", 2]],
        )
    ]

    def grade() -> dict:
        return evaluator.assess("test", q, result, spec, truth, planner.provider)

    assert grade()["pass"] and grade()["v2_0"]["passed"]
    truth[0]["stats"]["count"] = 3
    assert not grade()["pass"]
    truth[0]["stats"]["count"] = 4
    result.execution.fallback = False
    assert not grade()["pass"] and not grade()["consistent"]
    result.execution.fallback = True
    result.evidence = []
    result.references = []
    assert not grade()["pass"]
