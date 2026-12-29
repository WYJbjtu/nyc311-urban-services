"""Regressions for integration review defects; no paid requests or transcript substitutions."""

from collections.abc import Callable

import pytest

from backend.app.ai.decisions import Ask
from backend.app.ai.decomposition import decompose
from backend.app.ai.grounding import bind, fallback
from backend.app.ai.resources import identifier
from backend.app.ai.semantic import Query, Row, Table
from tests.test_analyst import agent, fixture
from tests.test_analyst import synthetic as synthetic

pytestmark = pytest.mark.anyio


def test_grouped_recovery_does_not_hide_other_boroughs() -> None:
    t = fixture(Query(group_by=["borough", "category"]))
    text = fallback([t], False)
    assert "BRONX" in text and "QUEENS" in text and "100%" in text


def test_scope_and_unsupported_interpretations() -> None:
    t = fixture(Query(boroughs=["QUEENS"], start="2025-08-01", end_inclusive="2025-08-31"))
    assert bind("August 1–31, 2025: [E1.total] requests in Queens.", [t]).references == ["E1.total"]
    assert bind("In August 2025, Queens had 553 requests.", [t]).rejected
    for sentence in (
        "十月随气温下降迅速回升。",
        "已排除人口规模影响。",
        "311 记录的是「有人打了电话」。",
        "最突出的特征是极强的季节性。",
        "Colder weather caused the increase.",
    ):
        assert bind(sentence, [t]).rejected
    assert not bind("放在一起比较，也不能证明存在跨年季节性。", []).rejected


def test_leaders_on_either_side_before_movement_order() -> None:
    q = Query(
        group_by=["category"],
        start="2025-09-01",
        end_inclusive="2025-09-30",
        baseline={"start": "2025-06-01", "end_inclusive": "2025-06-30"},
        leaders=1,
        order="rank_shift",
    )
    result = Table(id="E1", query=q)
    cells = ["Noise", "Mold", "Rodent", "Lead", "Graffiti"]
    decompose(
        result,
        [Row(labels=[k], count=n) for k, n in zip(cells, [100, 80, 3, 2, 1], strict=True)],
        [Row(labels=[k], count=n) for k, n in zip(cells, [90, 95, 1, 2, 3], strict=True)],
    )
    assert [r.labels for r in result.rows] == [["Mold"], ["Noise"]]
    assert result.truncated and result.rows[0].before_base == 186 and result.rows[0].base == 191
    assert result.rows[0].rank_delta == 1 and result.rows[1].rank_delta == -1


async def test_failed_discussion_not_counted_or_treated_as_missing_scope(
    synthetic: Callable,
) -> None:
    invalid = dict(goals=["discussion"], answer="There were 789 reports.")
    service = agent(
        invalid,
        invalid,
        dict(goals=["discussion"], purpose="discuss", answer="There is no verified finding yet."),
    )
    ids = dict(session_id=identifier(), conversation_id=identifier())
    a = await service.run(Ask(message="Can reports replace inspections?"), synthetic, **ids)
    assert (
        a.status == "provider_failure"
        and a.execution.completed == []
        and a.execution.unanswered == ["discussion"]
    )
    b = await service.run(Ask(message="Any caveats?", parent=a.parent), synthetic, **ids)
    assert b.status == "success" and not b.pending


async def test_conceptual_prose_survives_a_rejected_statistic(synthetic: Callable) -> None:
    mixed = dict(goals=["discussion"], answer="Reporting can be selective. There were 789 reports.")
    r = await agent(mixed, mixed).run(Ask(message="Explain bias"), synthetic)
    assert r.status == "partial" and "789" not in r.answer and "selective" in r.answer
    assert not r.evidence and not r.execution.tool_calls


async def test_relative_mismatch_cannot_be_published_even_as_a_fallback(
    synthetic: Callable,
) -> None:
    aug = dict(start="2025-08-01", end_inclusive="2025-08-31", boroughs=["QUEENS"])
    sep = dict(start="2025-09-01", end_inclusive="2025-09-30", boroughs=["QUEENS"])
    bad = dict(goals=["volume"], sources=["E2"], answer="[E2.total] in September.")
    service = agent(
        dict(goals=["volume"], queries=[aug]),
        dict(answer="[E1.total] in August."),
        dict(goals=["volume"], queries=[sep]),
        bad,
        bad,
    )
    ids = dict(session_id=identifier(), conversation_id=identifier())
    a = await service.run(Ask(message="August 2025 Queens total"), synthetic, **ids)
    b = await service.run(Ask(message="And the previous month?", parent=a.parent), synthetic, **ids)
    assert service.provider.seen[2].resolved_relative_period.start == "2025-07-01"
    assert b.status == "provider_failure" and not b.evidence and "September" not in b.answer


async def test_same_decision_contrast_waits_for_new_scalar(synthetic: Callable) -> None:
    ids = dict(session_id=identifier(), conversation_id=identifier())
    service = agent(
        dict(goals=["volume"], queries=[dict(start="2025-04-01", end_inclusive="2025-04-30")]),
        dict(answer="[E1.total] requests."),
        dict(
            goals=["comparison", "volume"],
            queries=[dict(start="2025-03-01", end_inclusive="2025-03-31")],
            contrasts=[{"before": "E2.1", "after": "E1.1"}],
        ),
        dict(sources=["E3"], answer="Difference: [E3.1.delta], [E3.1.change]."),
    )
    first = await service.run(Ask(message="April total?"), synthetic, **ids)
    r = await service.run(
        Ask(message="Percentage change vs previous month?", parent=first.parent), synthetic, **ids
    )
    assert r.status == "success" and [t.id for t in r.evidence] == ["E1", "E2", "E3"]
    assert len(r.execution.operations) == 1 and r.execution.evidence_reuse == ["E1"]
    assert r.execution.timeline[1]["inputs"] == ["E2.1", "E1.1"]
    assert all(step["status"] == "complete" and step["batch"] == 1 for step in r.execution.timeline)


async def test_unseen_rank_cannot_poison_later_computation(synthetic: Callable) -> None:
    comparison = dict(before="E1.1", after="E1.2")
    service = agent(
        dict(goals=["comparison"], queries=[{"group_by": ["category"]}], contrasts=[comparison]),
        dict(goals=["comparison"], contrasts=[comparison]),
        dict(answer="Change: [E2.1.delta]."),
    )
    r = await service.run(Ask(message="Compare the leaders."), synthetic)
    assert r.status == "success" and r.execution.timeline[1]["batch"] == 2
    assert service.provider.seen[1].feedback and not r.execution.repeated_tools


async def test_repeat_gives_targeted_synthesis_request_not_an_extra_query(
    synthetic: Callable,
) -> None:
    action = dict(goals=["volume"], queries=[{}])
    service = agent(action, action, dict(answer="[E1.total] requests."))
    r = await service.run(Ask(message="Total?"), synthetic)
    assert r.status == "success" and r.execution.tool_calls == 1
    assert service.provider.seen[-1].synthesis_requested
    assert b"Return an ANSWER now" in service.provider.seen[-1].payload("deepseek-flash")
