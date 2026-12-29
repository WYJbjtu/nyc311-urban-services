"""Offline decision-support review: typed public evidence and hypothetical inputs only."""

import pytest

from backend.app.ai.area_comparison import Comparison, Criteria, Place
from backend.app.ai.decisions import Decision, Reply
from backend.app.ai.grounding import bind
from backend.app.ai.housing import Housing, HousingResult, HousingRow
from backend.app.ai.profiles import AreaRow, Profile, ProfileResult
from backend.app.ai.rental_text import compose
from backend.app.ai.rentals import Rental, analyze
from backend.app.ai.semantic import InvalidAction, Query, Row, Table, summarize
from backend.app.ai.study_review import review_studies, study_text, supported
from backend.app.ai.transit_tools import Transit, TransitResult, TransitRow
from tests.test_presentation import trace
from tests.test_transit_assistant import commute


def screen() -> TransitResult:
    criteria = Criteria(budget=2110, bedrooms=[2], people=2, noise=True, heat=True)
    result = commute(Transit(operation="compare", max_transfers=1, criteria=criteria), "T1", {})
    result.comparison = Comparison(
        destination=Place(id="sample", name="Public", mode="place", lat=40, lon=-74),
        checked=result.checked,
        complete_samples=0,
        criteria=criteria,
        rows=[],
    )
    return result


def review(result: TransitResult, text: str, question: str = "") -> Reply:
    decision = Decision(goals=["transit", "rentals"], sources=[result.id], answer=text)
    reply, _ = review_studies(
        decision, trace(*decision.goals), [], [], False, False, transit=[result], question=question
    )
    return reply


def test_screen_coverage_never_reads_missing_market_metadata() -> None:
    item = screen()
    item.rows.clear()
    expected = {"transit", "rentals", "comparison", "discovery", "geography"}
    assert supported([], transit=[item]) == expected
    item.comparison.missing = ["rent"]
    assert supported([], transit=[item]) == expected
    reply = review(item, "No scheduled trip meets this time limit. Check a different departure.")
    assert reply.status == "success" and reply.execution.delivered_by["rentals"] == ["T1"]
    assert reply.execution.grounded
    item.checked = 0
    assert not supported([], transit=[item])
    item = screen()
    item.rows[0].metrics.update(
        residential_noise=0, district_requests=47, noise_share_pct=0, heat_per_100=1.4
    )
    assert {"volume", "normalization", "share", "housing"} <= supported([], transit=[item])
    reply = review(
        item, "[T1.1.heat_per_100] per 100 buildings. Noise share: [T1.1.noise_share_pct]."
    )
    assert reply.status == "success" and reply.answer == "1.4 per 100 buildings. Noise share: 0%."
    with pytest.raises(InvalidAction):
        study_text("[T1.1.residential_noise] per 100 buildings.", [], transit=[item])


@pytest.mark.parametrize(
    "claim",
    [
        "Sample Square is within your budget.",
        "The rents are cheaper here.",
        "I reviewed the prices.",
        "该地更便宜。",
        "这个街区符合你的预算。",
        "No option meets both constraints.",
        "Rent is $2026.",
        "Budget: $2,112.",
        "预算 2026。",
        "[R1.2.asking].",
        "[T8.1.median].",
        "[T77].",
    ],
)
def test_market_assertions_and_wrong_inputs_removed_locally(claim: str) -> None:
    reply = review(screen(), f"{claim} Check hot water before signing. Median [T1.1.median] min.")
    assert reply.answer == "Check hot water before signing. Median 22 min."
    assert reply.status == "partial" and reply.execution.removed_claims == 1
    assert reply.study_references == ["T1.1.median"]


def test_constraints_and_advice_not_treated_as_observations() -> None:
    item = screen()
    text = (
        "Your $2,110 budget, 2-bedroom, at most 1 transfer. "
        "Check the local table for areas within budget."
    )
    reply = review(item, text + " [T1]")
    assert reply.answer == text and reply.status == "success"
    text = "预算 2110 美元，2 人合租，最多 1 次换乘。出发前请核对实时到站信息。"
    assert review(item, text).answer == text
    advice = "If you can spare 6 minutes, take the simpler trip."
    assert review(item, advice, "What if I can spare 6 minutes?").answer == advice
    assert not review(item, "This takes 6 minutes.", "What if I can spare 6 minutes?").answer


def test_311_district_is_checked_per_referenced_cell() -> None:
    table = Table(id="E1", query=Query(group_by=["district"]))
    summarize(table, [Row(labels=["109"], count=123), Row(labels=["302"], count=54)])
    assert bind("Manhattan District 9: [E1.1.count] [E1].", [table]).text == (
        "Manhattan District 9: 123."
    )
    assert bind("Brooklyn District 2: [E1.1.count].", [table]).rejected
    assert bind("Manhattan District 99: [E1.1.count].", [table]).rejected
    assert bind("[P99] [R2.rent]", [table]).rejected


def test_rate_and_change_slots_keep_unit_subject_and_sign() -> None:
    source = ProfileResult(
        id="A2",
        baseline_id="A1",
        edition_sha256="fixture",
        query=Profile(denominator="population", boroughs=["BRONX"]),
        rows=[
            AreaRow(
                label="BRONX",
                borough="BRONX",
                geography="county",
                metrics={
                    "count": 8,
                    "rate": 4,
                    "change_pct": -20,
                    "rate_delta": -1,
                },
            )
        ],
    )
    assert {"comparison", "time", "normalization"} <= supported([], [source])
    assert study_text("Bronx: [A2.1.rate] per 1,000 people.", [], [source])[0] == (
        "Bronx: 4 per 1,000 people."
    )
    assert study_text("同比变化 [A2.1.change_pct]。", [], [source])[0] == "同比变化 -20%。"
    assert study_text("Fell by [A2.1.change_pct].", [], [source])[0] == "Fell by 20%."
    for bad in (
        "Queens: 8 requests.",
        "Raw count [A2.1.rate].",
        "It rose [A2.1.change_pct].",
        "[A2.1.change_pct] percentage points.",
        "每千人 [A2.1.count]。",
        "每千套 [A2.1.rate]。",
        "每千人增加 [A2.1.rate_delta]。",
        "[A2.1.rate] per 100 people.",
        "90% of residents.",
    ):
        with pytest.raises(InvalidAction):
            study_text(bad, [], [source])


def test_occupied_housing_unit_shorthand_is_expanded() -> None:
    source = ProfileResult(
        id="A1",
        edition_sha256="fixture",
        query=Profile(denominator="occupied"),
        rows=[AreaRow(label="BRONX", borough="BRONX", geography="county", metrics={"rate": 21})],
    )
    draft = Decision(goals=["normalization"], answer="每千套 [A1.1.rate] 件。")
    reply, feedback = review_studies(
        draft,
        trace("normalization"),
        [],
        [],
        False,
        True,
        profiles=[source],
    )
    assert not feedback and reply.answer == "每千套已入住住房 21 件。"
    with pytest.raises(InvalidAction):
        study_text("每千套全部住房 [A1.1.rate] 件。", [], [source])


def test_rate_change_extremes_use_the_bound_column() -> None:
    source = ProfileResult(
        id="A2",
        baseline_id="A1",
        edition_sha256="fixture",
        query=Profile(denominator="population", boroughs=["BRONX", "QUEENS"]),
        rows=[
            AreaRow(
                label=b,
                borough=b,
                geography="county",
                metrics={
                    "raw_delta": raw,
                    "rate_delta": normalized,
                },
            )
            for b, raw, normalized in [("BRONX", 10, 7), ("QUEENS", 20, 5)]
        ],
    )
    assert study_text("Largest increase: [A2.1.rate_delta].", [], [source])[1] == [
        "A2.1.rate_delta"
    ]
    with pytest.raises(InvalidAction):
        study_text("Largest increase: [A2.1.raw_delta].", [], [source])


def test_journey_duration_is_not_the_walk() -> None:
    item = commute(Transit(operation="journey"), "T1", {})
    item.rows[0].metrics = {"minutes": 24, "walk_min": 12}
    assert study_text("Walking time: [T1.1.walk_min] minutes.", [], transit=[item])[1]
    with pytest.raises(InvalidAction):
        study_text("Walking time: [T1.1.minutes] minutes.", [], transit=[item])


def test_transit_role_is_not_global_across_cards() -> None:
    item = commute(Transit(operation="history", kind="reliability"), "T1", {})
    item.rows = [
        TransitRow(label="Month", routes=[route], metrics={"cjtp_pct": score})
        for route, score in [("4", 84), ("5", 92)]
    ]
    assert study_text("4 train: [T1.1.cjtp_pct].", [], transit=[item])[0] == "4 train: 84%."
    for bad in (
        "5 train: [T1.1.cjtp_pct].",
        "[T1.1.cjtp_pct] minutes.",
        "4号线终点准时率 [T1.1.cjtp_pct]。",
    ):
        with pytest.raises(InvalidAction):
            study_text(bad, [], transit=[item])


def test_bad_hpd_rank_preserves_independent_findings_and_advice() -> None:
    source = HousingResult(
        id="H1",
        query=Housing(group_by=["borough"]),
        edition_sha256="fixture",
        observed_at="test",
        rows=[
            HousingRow(
                label=borough,
                borough=borough,
                district=None,
                group=None,
                metrics={"violations": 9 - rank, "raw_rank": rank, "rate_rank": rank},
            )
            for rank, borough in enumerate(["BRONX", "QUEENS"], 1)
        ],
    )
    draft = Decision(
        goals=["housing"],
        sources=["H1"],
        answer=(
            "The Bronx has [H1.1.violations] notices. Rankings changed. Check the boiler first."
        ),
    )
    reply, feedback = review_studies(
        draft, trace("housing"), [], [], False, False, housing=[source]
    )
    assert feedback and reply.status == "partial"
    assert reply.answer == "The Bronx has 8 notices. Check the boiler first."
    assert reply.study_references == ["H1.1.violations"]


@pytest.mark.parametrize("zh", [False, True])
@pytest.mark.parametrize("reverse", [False, True])
def test_personal_split_gaps_before_rounding_and_order(zh: bool, reverse: bool) -> None:
    scenarios = [(1350, 1), (3500, 3)]
    if reverse:
        scenarios.reverse()
    results = [
        analyze(Rental(metric="split", people=people, rent=rent, budget=1200), f"R{i}")
        for i, (rent, people) in enumerate(scenarios, 1)
    ]
    draft = Decision(
        goals=["rentals", "comparison"], answer="You save $9876.", sources=["R1", "R2"]
    )
    reply, feedback = review_studies(draft, trace(*draft.goals), [], [], False, zh, rentals=results)
    assert not feedback and reply.status == "success"
    compose(reply, "", zh)
    assert "9876" not in reply.answer
    assert all(v in reply.answer for v in ("$183.33", "$2,200", "$33.33", "$150", "$1,166.67"))
    assert ("方案 " if zh else "option ") + ("1" if reverse else "2") in reply.answer.split("\n")[0]
    assert reply.execution.explanation_source == "renderer"
    assert {"R1.1.share_gap", "R2.1.share_gap"} <= set(reply.study_references)
