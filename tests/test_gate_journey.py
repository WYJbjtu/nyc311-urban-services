"""Regression for row/metric/direction binding, without reading any local receipts."""

import pytest

from backend.app.ai.decisions import Decision, Reply
from backend.app.ai.journey_review import JourneyConflict
from backend.app.ai.study_review import restore_transit_findings, review_studies, study_text
from backend.app.ai.transit_tools import Transit, TransitResult, TransitRow
from tests.test_presentation import trace


@pytest.fixture
def alternatives() -> TransitResult:
    return TransitResult(
        id="T1",
        query=Transit(operation="journey"),
        date="2026-12-23",
        edition="test",
        note="",
        rows=[
            TransitRow(
                label="Origin → Campus",
                routes=routes,
                metrics=dict(minutes=total, walk_min=walk, wait_min=wait, transfers=transfers),
            )
            for routes, total, walk, wait, transfers in [
                (["7X", "7", "F"], 64.47, 12.52, 5.45, 2),
                (["7X", "G"], 66.78, 20.33, 1.95, 1),
                (["7", "F"], 69.97, 12.52, 10.95, 1),
            ]
        ],
    )


def test_tradeoffs_preserve_row_ids_metric_identity_and_ties(alternatives: TransitResult) -> None:
    data = alternatives.public()
    assert data["low_to_high"] == {
        "walk_min": [[1, 3], [2]],
        "wait_min": [[2], [1], [3]],
        "minutes": [[1], [2], [3]],
        "transfers": [[2, 3], [1]],
    }
    assert [row["row"] for row in data["rows"]] == ["T1.1", "T1.2", "T1.3"]
    alternatives.rows[0].metrics["wait_min"] = None
    assert "wait_min" not in alternatives.public()["low_to_high"]
    alternatives.query.operation = "compare"
    assert "low_to_high" not in alternatives.public()


def test_reversed_rationale_locally_replaced_once(alternatives: TransitResult) -> None:
    d = Decision(
        goals=["transit"],
        sources=["T1"],
        answer=(
            "The 7X → G option is the more practical choice: it has one transfer at Court Sq "
            "and less walking, though it is slightly slower overall. The 7X → 7 → F option "
            "is a little faster but requires two transfers and more walking. "
            "The 7 → F option is the slowest and has the longest wait. "
            "Allow extra time for the stairs."
        ),
    )
    reply, feedback = review_studies(
        d, trace("transit"), [], [], False, False, transit=[alternatives]
    )
    assert reply.status == "partial" and not feedback
    assert reply.execution.removed_claims == 2
    assert "more practical" not in reply.answer and "less walking" not in reply.answer
    assert reply.answer.count("Least walking: #1 / #3 (12.52 min) < #2 (20.33 min)") == 1
    assert "Shortest wait: #2 (1.95 min)" in reply.answer
    assert "The 7 → F option is the slowest" in reply.answer
    assert reply.answer.endswith("Allow extra time for the stairs.")
    assert {"T1.2.walk_min", "T1.1.walk_min", "T1.2.wait_min"} <= set(reply.study_references)
    original = reply.model_copy(deep=True)
    restore_transit_findings(reply, False)
    assert reply == original


@pytest.mark.parametrize("zh", [False, True])
def test_rejected_literals_restore_conditional_choices_once(
    alternatives: TransitResult, zh: bool
) -> None:
    alternatives.rows[2].metrics["wait_min"] = alternatives.rows[1].metrics["wait_min"]
    for row, ride in zip(alternatives.rows, [46.5, 44.5, 55.5], strict=True):
        row.metrics["ride_min"] = ride
    d = Decision(
        goals=["transit"],
        sources=["T1"],
        answer="方案二只要999分钟。" if zh else "Option 2 takes 999 minutes.",
    )
    reply, feedback = review_studies(d, trace("transit"), [], [], False, zh, transit=[alternatives])
    assert not feedback and reply.status == "partial" and reply.execution.fallback
    assert reply.execution.removed_claims == 1
    assert not any("low_to_high" in issue for issue in reply.execution.verification_issues)
    assert "999" not in reply.answer and "08:00" in reply.answer and "#2 7X → G" in reply.answer
    assert (
        "等车最短: #2 / #3 (1.95 分钟)" if zh else "Shortest wait: #2 / #3 (1.95 min)"
    ) in reply.answer
    assert ("换乘最少: #2 / #3" if zh else "Fewest transfers: #2 / #3") in reply.answer
    assert ("乘车时间最短: #2" if zh else "Shortest ride: #2") in reply.answer
    assert len(set(reply.study_references)) == reply.execution.checked_metrics == 15
    original = reply.model_copy(deep=True)
    restore_transit_findings(reply, zh)
    assert reply == original


def test_component_only_after_rejection_keeps_advice_and_restores_totals(
    alternatives: TransitResult,
) -> None:
    alternatives.rows[2].metrics["wait_min"] = None
    d = Decision(
        goals=["transit"],
        sources=["T1"],
        answer="9号线总用时[T1.1.minutes]分钟。方案一步行[T1.1.walk_min]分钟。请预留时间。",
    )
    reply, feedback = review_studies(
        d, trace("transit"), [], [], True, True, transit=[alternatives]
    )
    assert not feedback and reply.status == "partial" and not reply.execution.fallback
    assert "9号线" not in reply.answer and "总用时最短: #1 (64.47 分钟)" in reply.answer
    assert "等车最短" not in reply.answer and reply.answer.endswith("请预留时间。")
    assert "方案一步行" in reply.answer and reply.transit == [alternatives]
    assert reply.study_references.count("T1.1.walk_min") == 1
    assert "T1.1.minutes" in reply.study_references and "T1.2.minutes" in reply.study_references
    assert reply.execution.checked_metrics == len(reply.study_references)


@pytest.mark.parametrize("question", ["Which trip?", "Give exact times."])
def test_slots_do_not_attach_orphan_comparison_to_another_option(
    alternatives: TransitResult, question: str
) -> None:
    d = Decision(
        goals=["transit"],
        sources=["T1"],
        answer=(
            "Option 1 takes [T1.1.minutes] minutes. Option 2 is the fastest; "
            "it involves more walking ([T1.2.walk_min] minutes) and less waiting "
            "([T1.2.wait_min] minutes). Leave time for the stairs."
        ),
    )
    reply, feedback = review_studies(
        d, trace("transit"), [], [], False, False, transit=[alternatives], question=question
    )
    assert not feedback and reply.execution.removed_claims == 2
    assert "it involves" not in reply.answer and "Option 1 takes" in reply.answer
    assert reply.answer.count("Shortest wait: #2 (1.95 min)") == 1
    assert reply.answer.endswith("Leave time for the stairs.")


@pytest.mark.parametrize("operation", ["journey", "history", "live", "compare"])
def test_no_choices_without_scheduled_alternatives(
    alternatives: TransitResult, operation: str
) -> None:
    alternatives.query.operation = operation
    if operation == "journey":
        alternatives.rows.clear()
    reply = Reply(
        status="partial",
        execution=trace("transit"),
        answer="Check the schedule.",
        transit=[alternatives],
    )
    reply.execution.removed_claims = 1
    original = reply.model_copy(deep=True)
    restore_transit_findings(reply, False)
    assert reply == original


@pytest.mark.parametrize(
    "text",
    [
        "The second route involves less walking.",
        "The first option (7X → G) has less walking.",
        "7X → 7 → F (Option 2) has fewer transfers.",
        "It has less walking.",
        "[T1.2.walk_min] is shorter than [T1.1.walk_min].",
        "The first option is slower than the second option.",
        "The 7 → F option has the shortest wait.",
        "Option 1 has fewer transfers than option 2.",
        "The second option has [T1.1.walk_min] minutes of walking.",
        "7X → G has [T1.2.wait_min] minutes of walking.",
        "第二条比第三条换乘更少。",  # tied
        "第一条和第二条步行时间相同。",
        "第二条路线步行比第一条少。",
        "方案二等车最久。",
    ],
)
def test_factual_mismatch_is_not_a_preference(alternatives: TransitResult, text: str) -> None:
    with pytest.raises(JourneyConflict):
        study_text(text, [], transit=[alternatives])


@pytest.mark.parametrize(
    "text",
    [
        "The second option is a little faster than the third option.",
        "I prefer the second option for fewer transfers.",
        "I'd take the 7X → G because Court Sq feels easier.",
        "I prefer less walking.",
        "方案二步行更长，等车最短。",
        "第一条和第三条步行时间相同。",
        "第二条比第一条换乘更少。",
    ],
)
def test_valid_comparisons_and_subjective_advice_survive(
    alternatives: TransitResult, text: str
) -> None:
    assert study_text(text, [], transit=[alternatives]) == (text, [])


def test_duplicate_service_chain_is_not_a_unique_option(alternatives: TransitResult) -> None:
    alternatives.rows[1].routes = alternatives.rows[0].routes
    with pytest.raises(JourneyConflict):
        study_text("7X → 7 → F is fastest.", [], transit=[alternatives])
    assert study_text("Option 1 (7X → 7 → F) is fastest.", [], transit=[alternatives])[0]
