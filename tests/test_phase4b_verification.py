"""Synthetic evidence only. Exercise the same local review and recovery used for live turns."""

import pytest

from backend.app.ai.calculation import Calculation, calculate
from backend.app.ai.decisions import Decision, Reply
from backend.app.ai.grounding import bind
from backend.app.ai.profiles import AreaRow, Profile, ProfileResult
from backend.app.ai.semantic import InvalidAction, Query, Row, Table, summarize
from backend.app.ai.study_review import (
    restore_transit_findings,
    review_studies,
    study_text,
    supported,
)
from backend.app.ai.transit_tools import Transit, TransitResult, TransitRow
from tests.test_phase4a_review import screen
from tests.test_presentation import trace


def observation(q: Transit, *rows: TransitRow) -> TransitResult:
    return TransitResult(
        id="T1", query=q, date="2026-01 – 2026-02", edition="fixture", note="", rows=list(rows)
    )


def review(item: TransitResult, answer: str, question: str = "") -> tuple[Reply, list[str]]:
    decision = Decision(goals=["transit"], sources=[item.id], answer=answer)
    execution = trace("transit")
    execution.rounds.append({"stage": "review_evidence"})
    return review_studies(
        decision, execution, [], [], False, False, transit=[item], question=question
    )


def test_monthly_pair_direction_units_and_local_repair() -> None:
    item = observation(
        Transit(operation="history", kind="yoy"),
        TransitRow(
            label="2026-01 – 2026-02",
            mode="subway",
            metrics={
                "prior": 300,
                "rides": 330,
                "months": 2,
                "change_pct": 10,
            },
        ),
    )
    assert (
        study_text("Ridership rose from [T1.1.prior] to [T1.1.rides].", [], transit=[item])[0]
        == "Ridership rose from 300 to 330."
    )
    for bad in (
        "2026: [T1.1.prior].",
        "2025年：[T1.1.rides]。",
        "Ridership rose from [T1.1.rides] to [T1.1.prior].",
        "客流从[T1.1.prior]下降至[T1.1.rides]。",
        "[T1.1.rides] rides ([T1.1.change_pct] percentage points).",
    ):
        with pytest.raises(InvalidAction):
            study_text(bad, [], transit=[item])
    reply, feedback = review(item, "Ridership fell from [T1.1.prior] to [T1.1.rides].")
    assert not feedback and reply.status == "partial"
    assert "300 → 330 (+10.00%)" in reply.answer and "fell" not in reply.answer
    assert reply.execution.rounds[-1]["omitted"] == 1
    assert reply.execution.explanation_source == "renderer"
    assert reply.execution.validated and reply.execution.grounded
    original = reply.model_copy(deep=True)
    restore_transit_findings(reply, False)
    assert reply == original


def test_bus_route_identity_and_non_crowding_recovery() -> None:
    item = observation(
        Transit(operation="history", kind="bus", route="B26"),
        TransitRow(label="B26", routes=["B26"], metrics={"rides": 4123}, mode="bus"),
    )
    assert study_text("B26: [T1.1.rides].", [], transit=[item])[1]
    for bad in ("B26: [T1.1.rides] unique passengers.", "B26 日均 [T1.1.rides]。"):
        with pytest.raises(InvalidAction):
            study_text(bad, [], transit=[item])
    reply, feedback = review(item, "B82: [T1.1.rides]. Allow time to board.")
    assert not feedback and reply.status == "partial"
    assert "B26" in reply.answer and "B82" not in reply.answer and "4,123" in reply.answer
    assert "not crowding" in reply.answer and reply.answer.endswith("Allow time to board.")
    assert reply.study_references == ["T1.1.rides"]
    item.query.day = "weekday"
    reply, feedback = review(item, "B82: [T1.1.rides].")
    assert feedback and not reply.study_references  # no all-days fallback for a subset


def test_daily_average_is_distinct_from_a_trend_or_unknown_coverage() -> None:
    item = observation(
        Transit(operation="history", kind="bus", route="B26"),
        TransitRow(label="B26", metrics={"rides": 240, "average": 80, "days": 3}),
    )
    for q in ("Total and per day?", "日均是多少？"):
        assert "time" in supported([], transit=[item], question=q)
    for q in ("Daily average and trend?", "日均和逐日走势", "Daily trend"):
        assert "time" not in supported([], transit=[item], question=q)
    item.rows[0].metrics["days"] = None
    assert "time" not in supported([], transit=[item], question="日均是多少？")


def test_multi_line_recovery_stays_within_one_series_and_does_not_average() -> None:
    item = observation(
        Transit(operation="history", kind="reliability", mode="subway", route="A,C"),
        *[
            TransitRow(label="2026-02-01", routes=[route], metrics={"cjtp_pct": pct}, period="peak")
            for route, pct in [("A", 82.4), ("C", 91.6)]
        ],
    )
    with pytest.raises(InvalidAction):
        study_text("[T1.1.cjtp_pct] higher than [T1.2.cjtp_pct].", [], transit=[item])
    assert study_text("[T1.1.cjtp_pct] lower than [T1.2.cjtp_pct].", [], transit=[item])[1]
    reply, feedback = review(item, "C line: [T1.1.cjtp_pct]. Check alerts before leaving.")
    assert not feedback and reply.status == "partial"
    assert "A: 82.40%; C: 91.60%" in reply.answer and "87%" not in reply.answer
    assert reply.answer.endswith("Check alerts before leaving.")
    item.rows[0].period = "offpeak"
    reply, feedback = review(item, "C line: [T1.1.cjtp_pct].")
    assert feedback and not reply.study_references


def test_journey_preferences_do_not_duplicate_the_same_recovered_schedule() -> None:
    item = observation(
        Transit(operation="journey"),
        TransitRow(label="Campus → Office", routes=["2", "F"], metrics={"minutes": 30.4}),
    )
    other = item.model_copy(
        update={"id": "T2", "query": Transit(operation="journey", preference="fewer_transfers")}
    )
    reply = Reply(
        status="partial",
        answer="Try the earlier trip.",
        transit=[item, other],
        execution=trace("transit"),
    )
    reply.execution.removed_claims = 1
    restore_transit_findings(reply, False)
    assert reply.answer.count("2 → F") == 1
    assert reply.study_references == ["T1.1.minutes"]
    assert study_text(
        "Take the 2 to the transfer stop. Transfer to the F train.", [], transit=[item]
    )[0]
    for bad in ("The 2 minutes of walking matter.", "Take the R train.", "换乘Q线。"):
        with pytest.raises(InvalidAction):
            study_text(bad, [], transit=[item])


def test_next_arrival_needs_earliest_confirmed_direction_not_just_a_valid_feed_slot() -> None:
    item = observation(
        Transit(operation="live", station="Station", route="3"),
        *[
            TransitRow(
                label="Station",
                category="prediction",
                routes=["3"],
                direction=direction,
                arrival=f"2026-01-01T08:{minute:02}:00-05:00",
                feed_time="2026-01-01T07:59:50-05:00",
            )
            for direction, minute in [(None, 2), ("S", 4), ("S", 6)]
        ],
    )
    item.date = "2026-01-01T08:00:00-05:00"
    item.destination = "Station"
    question = "When is the next southbound 3?"
    for wrong in (1, 3):
        reply, feedback = review(item, f"Arrival: [T1.{wrong}.arrival].", question)
        assert not feedback and reply.status == "partial"
        assert "08:04:00" in reply.answer and reply.study_references == ["T1.2.arrival"]
    reply, feedback = review(item, "The next southbound 3 is [T1.2.arrival].", question)
    assert not feedback and reply.status == "success"
    for row in item.rows:
        row.feed_time = "2026-01-01T07:47:23-05:00"
    reply, feedback = review(item, "Arrival: [T1.2.arrival].", question)
    assert feedback and not reply.study_references and "08:04" not in reply.answer


def test_local_market_judgement_is_never_repaired_by_asking_for_a_price_again() -> None:
    item = screen()
    item.rows[0].metrics["heat_per_100"] = 2.5
    with pytest.raises(InvalidAction):
        study_text("HPD complaints: [T1.1.heat_per_100].", [], transit=[item])
    reply, feedback = review(item, "This area is affordable.")
    assert reply.status == "partial" and reply.transit and not feedback
    assert "affordable" not in reply.answer and "local comparison" in reply.answer
    assert reply.execution.explanation_source == "renderer"


def test_raw_increase_does_not_force_unrounded_float_or_relabel_movement_as_rank() -> None:
    profile = ProfileResult(
        id="A2",
        baseline_id="A1",
        edition_sha256="fixture",
        query=Profile(denominator="population"),
        rows=[
            AreaRow(
                label="BRONX",
                borough="BRONX",
                geography="county",
                metrics={
                    "rate_delta": 16.254859,
                    "raw_rank": 3,
                    "rate_rank": 1,
                    "rate_rank_move": 2,
                },
            )
        ],
    )
    for question, expected in (
        ("Compare raw increases with rates.", "16.25"),
        ("Exact values?", "16.254859"),
    ):
        reply, feedback = review_studies(
            Decision(goals=["comparison"], answer="Bronx: [A2.1.rate_delta]."),
            trace(),
            [],
            [],
            False,
            False,
            profiles=[profile],
            question=question,
        )
        assert not feedback and reply.answer == f"Bronx: {expected}."
    assert study_text("Rank rose from [A2.1.raw_rank] to [A2.1.rate_rank].", [], [profile])[1]
    for bad in (
        "Bronx rank [A2.1.rate_rank_move].",
        "Rank rose by [A2.1.rate_rank].",
        "Rank fell from [A2.1.raw_rank] to [A2.1.rate_rank].",
    ):
        with pytest.raises(InvalidAction):
            study_text(bad, [], [profile])


def test_calculation_direction_and_percentage_point_role_follow_source_units() -> None:
    table = Table(id="E1", query=Query(group_by=["borough"]))
    summarize(table, [Row(labels=["BRONX"], count=4), Row(labels=["QUEENS"], count=2)])
    gap = calculate(Calculation(op="subtract", args=["E1.1.count", "E1.2.count"]), [table], "C1")
    assert bind("Gap: [C1] percentage points.", [table], calculations=[gap]).rejected
    change = calculate(Calculation(op="change", args=["E1.2.count", "E1.1.count"]), [table], "C1")
    assert bind("It fell by [C1].", [table], calculations=[change]).rejected
    assert bind("It rose by [C1].", [table], calculations=[change]).text == "It rose by 100%."
