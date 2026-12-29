"""Product semantics, not an expected sequence for any particular user prompt."""

import asyncio
import json
from collections.abc import Callable
from pathlib import Path

import httpx
import pytest
from fastapi import FastAPI, HTTPException, Request
from pydantic import ValidationError

from backend.app.ai import billing, semantic
from backend.app.ai.analyst import Analyst
from backend.app.ai.decisions import Ask, Brief, Decision, View, public_question
from backend.app.ai.grounding import bind, views
from backend.app.ai.provider import LiveError
from backend.app.ai.resources import Policy, identifier
from backend.app.ai.semantic import Contrast, Query, Row, Table, contrast, summarize
from backend.app.api import ai
from backend.app.db.reader import DatabaseUnavailable, Reader
from backend.app.schemas.query import Parameters
from tests.test_deepseek import adapter, response
from tests.test_deepseek import isolate as isolate

pytestmark = pytest.mark.anyio


class Script:
    model = "script"
    name = "test"

    def __init__(self, *steps: dict | Exception) -> None:
        self.steps = iter(steps)
        self.seen: list[Brief] = []

    async def decide(self, brief: Brief) -> dict:
        self.seen.append(brief)
        item = next(self.steps)
        if isinstance(item, Exception):
            raise item
        return item


def fixture(q: Query, eid: str = "E1") -> Table:
    t = Table(id=eid, query=q)
    labels = {
        "month": ["2025-01-01", "2025-02-01"],
        "borough": ["BRONX", "QUEENS"],
        "category": ["Mold", "Rodent"],
    }
    rows = (
        [Row(labels=[labels[d][i] for d in q.group_by], count=n) for i, n in enumerate([2, 8])]
        if q.group_by
        else [Row(count=10)]
    )
    summarize(t, rows)
    return t


@pytest.fixture
def synthetic(monkeypatch: pytest.MonkeyPatch) -> Callable:
    monkeypatch.setattr(semantic, "verify", lambda _: None)
    monkeypatch.setattr(semantic, "aggregate", lambda c, q, eid: fixture(q, eid))

    async def snapshot(work: Callable) -> None:
        await asyncio.sleep(0)
        work(None)

    return snapshot


def agent(*steps: dict | Exception) -> Analyst:
    return Analyst(Script(*steps), lambda _: None, policy=Policy(), campaign_id="test")


def test_computation_bases_ties_gaps_percent_and_comparisons() -> None:
    t = Table(id="E1", query=Query(group_by=["borough", "category"], top=1))
    summarize(
        t,
        [
            Row(labels=[b, c], count=n)
            for b, c, n in [("BRONX", "Rodent", 4), ("BRONX", "Mold", 4), ("QUEENS", "Noise", 7)]
        ],
    )
    assert t.total == 15 and t.truncated and t.ties_cut
    assert [(r.labels[-1], r.share, r.base) for r in t.rows] == [("Mold", 50, 8), ("Noise", 100, 7)]
    v = contrast(Contrast(before="E1.2", after="E1.1", metric="share"), [t], "E2").rows[0]
    assert (v.delta, v.change, v.ratio) == (-50, -50, 0.5)
    trend = Table(id="E3", query=Query(group_by=["month"]))
    summarize(trend, [Row(labels=[f"2025-0{i}-01"], count=n) for i, n in [(1, 0), (2, 8), (4, 4)]])
    assert trend.rows[1].delta == 8 and trend.rows[1].change is None
    assert trend.rows[2].delta is None
    assert not views(
        Decision(goals=["time"], answer="Trend", views=[View(source="E3", kind="line")]), [trend]
    )


@pytest.mark.parametrize(
    "patch",
    [
        {"categories": ["Unverified"]},
        {"categories": ["Noise"], "exclude": ["Noise"]},
        {"group_by": ["borough", "borough"]},
        {"group_by": ["month", "week"]},
        {"group_by": ["day"], "top": 1},
        {"boroughs": ["QUEENS"], "districts": [201]},
        {"group_by": ["latitude"]},
        {"sql": "SELECT"},
        {"agencies": ["XYZ"]},
        {"start": "2025-11-01"},
        {"districts": [True]},
        {"districts": [105, 105]},
    ],
)
def test_closed_query_algebra(patch: dict) -> None:
    with pytest.raises(ValidationError):
        Query(**patch)


@pytest.mark.parametrize(
    "message",
    [
        "123 Broadway",
        "my password",
        "-73.9824",
        "raw requests",
        "Export CSV",
        "个人地址",
        "SELECT *",
        "电话 999",
        "private key",
        "read /root/files",
        "name@example.org",
        "apartment",
        "12 Lake Street",
        "纬度坐标",
    ],
)
def test_private(message: str) -> None:
    assert not public_question(message)


@pytest.mark.parametrize(
    "message",
    [
        "by neighborhood",
        "公园附近",
        "What about street conditions?",
        "Housing issues?",
        "租金数据有什么缺失？",
        "Can counts measure incidents?",
        "10月",
        "Are population rates available?",
    ],
)
def test_public_discussion(message: str) -> None:
    assert public_question(message)


def test_cells_and_free_language() -> None:
    tables = [fixture(Query(group_by=["borough"]))]
    prose = bind(
        "Queens: [E1.1.count] ([E1.1.share]). These reports prove nothing about cause. "
        "Bronx: 981. Bronx: [E1.1.count]. Missing: [E1.9.count].",
        tables,
    )
    assert prose.text == "Queens: 8 (80%). These reports prove nothing about cause."
    assert prose.rejected == 3
    assert bind("[E1.1.count] closed requests.", tables).rejected
    assert bind("[E1.1.count][E1.2.count] reports.", tables).rejected
    assert bind("2025年1月至10月，皇后区占[E1.1.share]。这是线索，不是原因。", tables).rejected == 0
    for bad in [
        "[E1.1.hours]",
        "999 requests.",
        "增长了两倍。",
        "[E1.1.unknown]",
        "<script>run()</script>",
    ]:
        assert not bind(bad, tables).text


def test_metadata_is_not_an_executable_argument() -> None:
    mixed = Decision.from_wire(
        {
            "goals": ["mix"],
            "queries": [{"group_by": ["category"], "all_categories_base": True}],
            "answer": "PREMATURE",
            "views": [{"html": "invalid"}],
        }
    )
    assert not mixed.answer and not mixed.views and not mixed.queries[0].all_categories_base
    with pytest.raises(ValidationError):
        Decision.from_wire({"goals": ["volume"], "queries": [{"sql": "SELECT"}]})
    concept = Decision.from_wire(
        {"goals": ["discussion"], "answer": "Rent is absent.", "missing": ["rent prices"]}
    )
    assert concept.answer and not concept.missing


def test_valid_numbers_need_the_right_baseline_and_rank() -> None:
    t = Table(id="E2", query=Query(group_by=["month"]))
    summarize(
        t, [Row(labels=[f"2025-0{i}-01"], count=n) for i, n in enumerate([93, 60, 45, 44], 1)]
    )
    assert bind("4月是2月的[E2.4.ratio]倍。", [t]).rejected
    assert not bind("4月是3月的[E2.4.ratio]倍。", [t]).rejected
    assert bind("The second largest drop was [E2.4.change].", [t]).rejected
    assert not bind("The second largest drop was [E2.3.change].", [t]).rejected
    assert bind("全年最低值是[E2.4.count]。", [t]).text == "观察期内最低值是44。"
    assert bind("There were 93 reports.", [t]).references == ["E2.1.count"]


async def test_board_without_prose_keeps_both_objectives(synthetic: Callable) -> None:
    goals = ["time", "mix"]
    q = {"districts": [308], "start": "2025-06-01", "end_inclusive": "2025-06-30"}
    service = agent(
        {"goals": goals, "clarify": {"slot": "area", "district_number": 8}},
        {"goals": goals, "queries": [dict(q, group_by=["month"]), dict(q, group_by=["category"])]},
        {
            "goals": goals,
            "sources": ["E1", "E2"],
            "answer": "[E1.1.count] then [E1.2.count]. Rodent: [E2.1.count].",
        },
    )
    ids = dict(session_id=identifier(), conversation_id=identifier())
    a = await service.run(
        Ask(message="Monthly categories in District 8 in June 2025"), synthetic, **ids
    )
    assert a.pending.grain == "month" and a.pending.scope.start == "2025-06-01"
    assert a.status == "clarify" and a.answer and not a.execution.tool_calls
    b = await service.run(Ask(message="Brooklyn", parent=a.parent), synthetic, **ids)
    assert b.status == "success" and b.execution.resumed and b.execution.completed == sorted(goals)


def test_refinement_inherits_verified_filters_and_clipped_time() -> None:
    t = fixture(
        Query(
            start="2025-01-15",
            end_inclusive="2025-02-10",
            group_by=["month"],
            boroughs=["QUEENS"],
            exclude=["Mold"],
        )
    )
    assert t.extremes()["max_count"] == ["E1.2"]
    scoped = semantic.refine(Query(focus="E1.2", group_by=["agency"]), [t])
    assert (scoped.start, scoped.end_inclusive) == ("2025-02-01", "2025-02-10")
    assert scoped.boroughs == ["QUEENS"] and scoped.exclude == ["Mold"]
    for q in [Query(focus="E1.2", boroughs=["BRONX"]), Query(focus="E1.4")]:
        with pytest.raises(semantic.InvalidAction):
            semantic.refine(q, [t])


async def test_declaring_supported_metrics_missing_does_not_end_work(
    synthetic: Callable, monkeypatch: pytest.MonkeyPatch
) -> None:
    def data(c: object, q: Query, eid: str) -> Table:
        t = fixture(q, eid)
        if q.closure:
            t.rows[0].hours = 4.25
        return t

    monkeypatch.setattr(semantic, "aggregate", data)
    service = agent(
        dict(goals=["volume", "closure"], queries=[{"closure": False}]),
        dict(goals=["volume"], sources=["E1"], answer="[E1.total] requests.", missing=["closure"]),
        dict(goals=["closure"], queries=[{"focus": "E1.1"}]),
        dict(sources=["E2"], answer="[E2.total] requests. Median [E2.1.hours] hours."),
    )
    answer = await service.run(Ask(message="Count and median closure time"), synthetic)
    assert answer.status == "success" and "4.25" in answer.answer
    assert answer.execution.filled_fields == ["closure"] and answer.execution.revisions == 1


async def test_adaptive_parallel_investigation_and_memory(synthetic: Callable) -> None:
    goals = ["time", "geography", "comparison"]
    service = agent(
        dict(goals=goals, queries=[{"group_by": ["month"]}, {"group_by": ["borough"]}]),
        dict(goals=goals, contrasts=[{"before": "E1.1", "after": "E1.2"}]),
        dict(
            goals=goals,
            sources=["E3", "E2"],
            answer="Queens had [E2.1.count]. The change was [E3.1.change].",
        ),
        dict(
            goals=["explanation"],
            sources=["E2"],
            answer="[E2.1.share] of the selected reports, not of residents.",
        ),
        dict(goals=["discussion"], answer="There is no population denominator."),
    )
    ids = dict(session_id=identifier(), conversation_id=identifier())
    reply = await service.run(Ask(message="Look for differences"), synthetic, **ids)
    assert reply.status == "success" and reply.answer == "Queens had 8. The change was 300%."
    assert len(service.provider.seen[1].evidence) == 2
    assert reply.execution.timeline[0]["execution"] == "parallel"
    assert reply.execution.revisions == 1 and not reply.execution.unanswered
    second = await service.run(
        Ask(message="What does that share mean?", parent=reply.parent), synthetic, **ids
    )
    assert second.evidence[0].reused and second.execution.reused_tools == 1
    assert second.execution.tool_calls == 0 and second.execution.operations == []
    third = await service.run(
        Ask(message="Can reports be used as population rates?", parent=second.parent),
        synthetic,
        **ids,
    )
    assert not third.evidence and third.status == "success" and third.execution.model_calls == 1
    with pytest.raises(HTTPException):
        await service.run(Ask(message="why?", parent=reply.parent), synthetic)


async def test_incomplete_count_forces_revision_and_clarification_survives(
    synthetic: Callable,
) -> None:
    goals = ["time", "geography"]
    service = agent(
        dict(
            goals=goals,
            clarify={"slot": "area", "district_number": 3, "scope": {"categories": ["Noise"]}},
            answer="Which borough?",
        ),
        dict(goals=["volume"], continuation=True, queries=[{}]),
        dict(goals=["volume"], answer="Total [E1.total].", sources=["E1"]),
        dict(goals=goals, queries=[{"group_by": ["month"]}, {"group_by": ["borough"]}]),
        dict(
            goals=goals,
            answer="[E2.1.count] then [E2.2.count]. Queens had [E3.1.count].",
            sources=["E2", "E3"],
        ),
    )
    ids = dict(session_id=identifier(), conversation_id=identifier())
    a = await service.run(Ask(message="Noise in District three"), synthetic, **ids)
    assert a.status == "clarify" and not a.execution.operations
    b = await service.run(Ask(message="Use citywide instead", parent=a.parent), synthetic, **ids)
    assert service.provider.seen[1].context.pending.scope.categories == ["Noise"]
    assert service.provider.seen[3].feedback and b.execution.resumed
    assert b.status == "success" and b.execution.recovery[0].resolved


async def test_no_progress_and_synthesis_failure(synthetic: Callable) -> None:
    action = {"goals": ["volume"], "queries": [{}]}
    for later in [(action, action), (LiveError("timeout"),)]:
        answer = await agent(action, *later).run(Ask(message="How many?"), synthetic)
        assert answer.status == "partial" and answer.execution.fallback
        assert "10 requests" in answer.answer and answer.execution.tool_calls == 1
    invalid = dict(goals=["volume"], answer="Here: [E1.total]. Invented: 899.", sources=["E1"])
    result = await agent(action, invalid, invalid).run(Ask(message="How many?"), synthetic)
    assert result.status == "partial" and "899" not in result.answer and "Here: 10" in result.answer


async def test_no_fixed_round_or_tool_count(synthetic: Callable) -> None:
    calls = [dict(goals=["volume"], queries=[{"start": f"2025-01-0{n}"}]) for n in range(1, 9)]
    service = agent(*calls, dict(goals=["volume"], answer="Total [E8.total].", sources=["E8"]))

    async def growing(work: Callable) -> None:
        await synthetic(work)

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(
            semantic, "aggregate", lambda c, q, eid: Table(id=eid, query=q, total=int(eid[1:]))
        )
        result = await service.run(Ask(message="Look for differences"), growing)
    assert result.status == "success" and result.execution.model_calls == 9
    assert result.execution.tool_calls == 8 and not result.execution.exhausted


async def test_cancel_and_failed_scope(synthetic: Callable) -> None:
    action = dict(goals=["volume"], queries=[{"categories": ["Noise"]}])
    logs = []
    service = Analyst(Script(action, action), logs.append, policy=Policy(), campaign_id="test")
    start = asyncio.Event()

    async def slow(work: Callable) -> None:
        start.set()
        await asyncio.Event().wait()

    task = asyncio.create_task(service.run(Ask(message="Noise"), slow))
    await asyncio.wait_for(start.wait(), 1)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert logs[0]["outcome"] == "cancelled" and not service.memory.entries

    async def unavailable(work: Callable) -> None:
        raise DatabaseUnavailable

    answer = await service.run(Ask(message="Noise"), unavailable)
    assert answer.status == "database_unavailable" and not answer.evidence
    assert service.memory.entries[answer.parent].context.failed_scopes[0].categories == ["Noise"]


@pytest.mark.usefixtures("isolate")
async def test_stream_disconnect_is_not_a_background_run(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    started = asyncio.Event()
    ended = asyncio.Event()

    async def blocked(req: httpx.Request) -> httpx.Response:
        started.set()
        try:
            await asyncio.Event().wait()
        finally:
            ended.set()
        raise AssertionError

    monkeypatch.setattr(ai, "configured_provider", lambda: adapter(blocked))
    monkeypatch.setattr(ai, "LOG", tmp_path / "stream.jsonl")
    app = FastAPI()
    ai.register(app)
    sent = []
    scope = {
        "type": "http",
        "app": app,
        "headers": [(b"content-type", b"application/json"), (b"accept", b"application/x-ndjson")],
    }
    once = [b'{"message":"Explain reporting bias"}']

    async def receive() -> dict:
        if once:
            return {"type": "http.request", "body": once.pop(), "more_body": False}
        await started.wait()
        return {"type": "http.disconnect"}

    async def send(item: dict) -> None:
        sent.append(item)

    response = await ai.chat(Request(scope, receive), Reader(None), Parameters())
    await asyncio.wait_for(response(scope, receive, send), 2)
    await asyncio.wait_for(ended.wait(), 1)
    assert not app.state.strategy.memory.entries and not app.state.ai_slots.locked()
    assert not any(b'"answer"' in s.get("body", b"") for s in sent)
    assert json.loads(ai.LOG.read_text())["outcome"] == "cancelled"
    assert len(billing.LEDGER.read_text().splitlines()) == 2


@pytest.mark.usefixtures("isolate")
async def test_transport_projection_retry_and_redaction(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, synthetic: Callable
) -> None:
    requests = []
    bodies = iter(
        [
            httpx.Response(503),
            response(text=json.dumps(dict(goals=["volume"], queries=[{}]))),
            response(
                text=json.dumps(
                    dict(goals=["volume"], sources=["E1"], answer="Observed [E1.total].")
                )
            ),
        ]
    )

    def handler(req: httpx.Request) -> httpx.Response:
        requests.append(json.loads(req.content))
        return next(bodies)

    monkeypatch.setattr(ai, "configured_provider", lambda: adapter(handler))
    monkeypatch.setattr(ai, "LOG", tmp_path / "trace.jsonl")
    app = FastAPI()
    ai.register(app)
    service = app.state.strategy
    text = "Review the historical request total"
    a = await service.run(Ask(message=text), synthetic)
    assert a.status == "success" and a.execution.outcome == "recovered_success"
    assert len(requests) == 3 and len(billing.LEDGER.read_text().splitlines()) == 6
    assert a.execution.estimated_usd is None  # failed request had no usage receipt
    assert a.execution.retries == 1 and a.execution.completed == ["volume"]
    for token in [text, a.answer, a.parent, "hidden-do-not-replay"]:
        assert token not in ai.LOG.read_text()
    for token in [
        a.execution.run_id,
        semantic.EDITION,
        "hidden-do-not-replay",
        "database_url",
        "proof",
    ]:
        assert token not in json.dumps(requests)
    assert json.loads(requests[-1]["messages"][1]["content"])["evidence"][0]["total"] == 10
    bad = await service.run(Ask(message="Coordinates for 1 Broadway"), synthetic)
    assert bad.status == "unsupported" and len(requests) == 3
