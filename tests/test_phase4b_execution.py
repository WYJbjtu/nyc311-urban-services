"""Product protocol: progress, action identity, rank movement and disclosure boundaries."""

import json
from collections.abc import Callable

import httpx
import pytest

from backend.app.ai import temporal
from backend.app.ai.analyst import Analyst, completed_reads, normalize_action
from backend.app.ai.decisions import Ask, Brief, Context
from backend.app.ai.deepseek import DeepSeek, adaptive_step
from backend.app.ai.privacy import public_question
from backend.app.ai.profiles import align_comparisons
from backend.app.ai.resources import Policy
from backend.app.ai.semantic import Query
from backend.app.ai.transit_tools import Transit, TransitResult
from tests.test_analyst import agent, fixture
from tests.test_analyst import synthetic as synthetic
from tests.test_deepseek import MODEL, response
from tests.test_deepseek import isolate as isolate
from tests.test_phase4a_comparisons import panel


def test_requests_for_aggregate_changes_do_not_authorize_raw_records() -> None:
    for question in ("raw increases across periods", "按原始增量排序", "原始计数和标准化数值"):
        assert public_question(question)
    for question in (
        "raw records",
        "raw increases: export CSV",
        "原始记录",
        "原始增量及投诉人地址",
        "逐条原始数据",
    ):
        assert not public_question(question)


def test_competition_rank_move_is_not_level_change() -> None:
    a = panel(1, {"BRONX": 20, "BROOKLYN": 100, "QUEENS": 60})
    b = panel(2, {"QUEENS": 20, "BROOKLYN": 160, "BRONX": 30})
    align_comparisons([a, b])
    assert [r.metrics["delta_rank_move"] for r in b.rows] == [0, -1, 1]
    assert b.public()["comparison"]["largest_rise_delta_rank_move"] == ["A2.3"]
    align_comparisons([b])
    assert not any("delta_rank_move" in r.metrics for r in b.rows)


def test_calendar_projects_only_typed_days(monkeypatch: pytest.MonkeyPatch) -> None:
    from scripts import refresh_transit_history

    row = dict(first="2025-06-01", last="2026-06-01", id="gxb3-akrn", name="untrusted")
    monkeypatch.setattr(
        refresh_transit_history,
        "status",
        lambda: dict(
            sources=[row, dict(row, id="unknown"), dict(row, id="xfre-bxip", last="not a date")]
        ),
    )
    assert temporal.transit_windows.__wrapped__() == {"bus": ["2025-06-01", "2026-06-01"]}


def test_specific_schema_repairs_are_not_triggered_by_feedback_prose() -> None:
    b = Brief(question="Explain this result", context=Context(), evidence=[], objectives=[])

    def prompt(feedback: str) -> str:
        b.feedback = [feedback]
        return json.loads(b.payload("test"))["messages"][0]["content"]

    plain = prompt("Use verified transit figures in the answer.")
    assert len(prompt("transit: invalid_parameters")) > len(plain)
    for kind in ("bus", "yoy"):
        assert f'"kind":"{kind}"' in plain
    assert "map:true" not in plain


def test_only_an_unambiguous_timetable_day_can_be_a_date() -> None:
    q = dict(operation="journey", day="2026-12-23", max_transfers=0)
    assert normalize_action(Transit, q) == dict(operation="journey", date=q["day"], max_transfers=0)
    for bad in (dict(q, day="weekday"), dict(q, date="2026-12-24"), dict(q, operation="history")):
        assert normalize_action(Transit, bad) == bad


def test_handoff_requires_exact_identity_not_just_prior_success() -> None:
    old = Transit(
        operation="compare", destination="Library", criteria={"noise": True, "heat": True}
    )
    edit = Transit(previous=1, criteria={"heat": False})
    t = TransitResult(
        id="T1", date="2026-01-01", edition="static", note="", query=edit.apply([old])
    )
    b = Brief(
        question="Edit this choice",
        context=Context(previous_transit=[old]),
        evidence=[fixture(Query())],
        objectives=[],
        transit_results=[t],
    )
    assert completed_reads({"transit": [edit]}, b) == ["T1"]
    assert not completed_reads({"transit": [old]}, b)
    assert not completed_reads({"transit": [Transit(previous=2)]}, b)
    assert not completed_reads({"transit": [edit], "queries": [Query(boroughs=["QUEENS"])]}, b)
    assert completed_reads({"queries": [Query()]}, b) == ["E1"]
    b.evidence[0].reused = True
    assert not completed_reads({"queries": [Query()]}, b)
    b.feedback = ["Invalid action"]
    assert adaptive_step(b) is None  # local comparison never decides the provider


@pytest.mark.anyio
async def test_echo_with_a_draft_is_verified_without_reissuing_the_read(
    synthetic: Callable,
) -> None:
    q = dict(goals=["volume"], queries=[{}])
    s = agent(q, dict(q, answer="There were [E1.total] requests.", sources=["E1"]))
    r = await s.run(Ask(message="How many requests?"), synthetic)
    assert r.execution.tool_calls == 1 and r.execution.repairs == 0
    assert r.execution.rounds[-1]["echoed"] == ["E1"]
    assert "10" in r.answer and r.execution.grounded


@pytest.mark.anyio
@pytest.mark.usefixtures("isolate")
@pytest.mark.parametrize(
    "profile,expected",
    [("fast", ["disabled"] * 3), ("adaptive", ["disabled", "enabled", "enabled"])],
)
async def test_recover_without_restarting_or_upgrading_manual_turns(
    profile: str, expected: list[str], synthetic: Callable
) -> None:
    seen = []

    def reply(req: httpx.Request) -> httpx.Response:
        body = json.loads(req.content)
        seen.append(body["thinking"]["type"])
        data = json.loads(body["messages"][1]["content"])
        if len(seen) == 1:
            # A plan without an action is not a successful retrieval.
            proposal = {"goals": ["volume"]}
        elif not data["evidence"]:
            proposal = dict(goals=["volume"], queries=[{}])
        else:
            proposal = dict(
                goals=["volume"], answer="There were [E1.total] requests.", sources=["E1"]
            )
        return response(text=json.dumps(proposal), model=body["model"])

    provider = DeepSeek(MODEL, transport=httpx.MockTransport(reply))
    s = Analyst(provider, lambda _: None, policy=Policy(), campaign_id="test")
    r = await s.run(Ask(message="How many requests?", profile=profile), synthetic)
    assert r.execution.tool_calls == 1 and "10" in r.answer
    assert r.execution.policy == "observe" and seen == expected
    assert ("→" in r.execution.routing) == (profile == "adaptive")
    assert provider.reasoning == "disabled"
