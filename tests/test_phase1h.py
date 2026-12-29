"""1H product behavior, including both kinds of verification error. No paid requests."""

import json
from collections.abc import Callable

import httpx
import pytest
from pydantic import ValidationError

from backend.app.ai.analyst import Analyst
from backend.app.ai.calculation import Calculation, calculate
from backend.app.ai.decisions import Ask, Brief, Context, public_question
from backend.app.ai.deepseek import DeepSeek
from backend.app.ai.grounding import bind
from backend.app.ai.meaning import aligned_pair, constrain, objective
from backend.app.ai.provider import LiveError
from backend.app.ai.resources import Policy, identifier
from backend.app.ai.semantic import InvalidAction, Query
from evaluation.ai.phase1h_offline import focused
from evaluation.ai.reliability import evidence
from tests.test_analyst import agent
from tests.test_analyst import synthetic as synthetic
from tests.test_deepseek import isolate as isolate
from tests.test_deepseek import response

pytestmark = pytest.mark.anyio


def ids() -> dict:
    return dict(session_id=identifier(), conversation_id=identifier())


def test_accept_real_and_illustrative_values_reject_database_inventions() -> None:
    assert not focused()
    assert bind(
        "Brooklyn recorded 100,000 requests.", [], question="Suppose Brooklyn had 100,000 requests."
    ).rejected
    assert bind("The database recorded 20%.", [], question="Assume 20%.").rejected
    assert bind("Queens: 7,144 reports.", evidence()).rejected
    assert not bind(
        "If there were 2 reports among 10, the share would be 20%.", evidence()
    ).rejected


@pytest.mark.parametrize(
    "text",
    [
        "40.7128, -74.0060",
        "40.71 -74.00",
        "Calculate -73.9824",
        "12 King St, 26.15%",
        "Coordinates 12.25%",
        "Show 12345678 requests",
        "123 Broadway at 20.2%",
        "计算密码 1.1%",
    ],
)
def test_not_a_privacy_bypass(text: str) -> None:
    assert not public_question(text)


@pytest.mark.parametrize(
    ("op", "values", "expected"),
    [
        ("sum", [1, 2, 3], 6),
        ("subtract", [35.72, 26.15], 9.57),
        ("multiply", [2.5, 4], 10),
        ("divide", [7, 2], 3.5),
        ("change", [20, 15], -25),
        ("percent", [20000, 100000], 20),
        ("mean", [1, 2, 6], 3),
        ("median", [1, 4, 10, 20], 7),
        ("rank", [8, 9, 8, 7], 2),
        ("max", [2, 5, 3], 5),
        ("min", [2, 5, 3], 2),
    ],
)
def test_calculator(op: str, values: list, expected: float) -> None:
    c = calculate(Calculation(op=op, args=values), [], "C1")
    assert c.value == expected and not c.refs


def test_safe_inputs_and_cohorts() -> None:
    tables = evidence()
    for a in [True, "open('/tmp/local')", "E1.1.count + 1", float("nan"), 10**40]:
        with pytest.raises(ValidationError):
            Calculation(op="sum", args=[a])
    for op, values in [
        ("divide", [2, 0]),
        ("change", [0, 8]),
        ("divide", [4]),
        ("mean", ["E99.1.count"]),
        ("percent", ["E1.1.count", "E5.1.base"]),
        ("change", ["E2.1.before", "E2.2.count"]),
    ]:
        with pytest.raises(InvalidAction):
            calculate(Calculation(op=op, args=values), tables, "C1")
    c = calculate(Calculation(op="percent", args=["E2.1.delta", "E2.1.net"]), tables, "C1")
    assert c.value == 45.29
    assert bind("Bronx: [C1].", tables, calculations=[c]).references == c.refs
    assert bind("Queens: [C1].", tables, calculations=[c]).rejected
    toy = calculate(Calculation(op="sum", args=[100, 400]), [], "C1")
    assert bind("Brooklyn recorded [C1] reports.", tables, calculations=[toy]).rejected
    assert not bind("If we added these, we would get [C1].", tables, calculations=[toy]).rejected
    assert bind("Queens: [C2].", tables, calculations=[toy]).rejected
    assert bind("The observed total was [C1].", tables, calculations=[toy]).rejected
    assert bind("The total was [C1].", tables, calculations=[toy]).rejected


def test_recalled_data_do_not_turn_scientific_steps_into_rank_claims() -> None:
    text = "First, compare reporting habits in the Bronx. A campaign could change participation."
    assert bind(text, [evidence()[1]], discussion=True).text == text
    assert bind("The Bronx had 93,024 reports.", evidence(), discussion=True).rejected


@pytest.mark.parametrize(
    "question",
    [
        "假设十次中有2次成功，成功率是多少？",
        "What is the mean of 2 and 4? No data lookup.",
        "Explain why a median closure time can fall. No data lookup.",
    ],
)
async def test_model_cannot_override_explicit_local_analysis(question: str) -> None:
    async def forbidden(_: Callable) -> None:
        pytest.fail("This task needs no database access")

    service = agent(
        dict(goals=["volume"], queries=[{}]), dict(answer="These are hypothetical inputs.")
    )
    r = await service.run(Ask(message=question), forbidden)
    assert r.status == "success" and not r.evidence and not r.execution.operations
    assert r.execution.model_calls == 2 and service.provider.seen[-1].feedback


async def test_bad_calculation_keeps_other_evidence_without_reassigning_slots(
    synthetic: Callable,
) -> None:
    service = agent(
        dict(queries=[{}]),
        dict(
            answer="Total: [E1.total]. Difference: [C1]. Ratio: [C2].",
            calculations=[dict(op="exec", args=[5]), dict(op="divide", args=[6, 3])],
        ),
    )
    r = await service.run(Ask(message="Total?"), synthetic)
    assert r.status == "partial" and r.answer == "Total: 10."
    assert not r.calculations and r.execution.removed_claims == 2 and r.execution.repairs == 0


def test_arithmetic_keeps_units_and_order() -> None:
    tables = evidence()
    comparison = objective("February versus March").comparison
    for op, args in [
        ("subtract", ["E2.1.count", "E2.1.share"]),
        ("subtract", ["E2.1.before_share", "E2.1.share"]),
        ("percent", ["E2.1.delta", "E2.1.base"]),
    ]:
        with pytest.raises(InvalidAction):
            calculate(Calculation(op=op, args=args), tables, "C1", comparison)
    c = calculate(Calculation(op="percent", args=["E2.1.count", "E2.1.base"]), tables, "C1")
    assert bind("Bronx: [C1]%.", tables, calculations=[c]).text == "Bronx: 35.72%."
    assert bind("Bronx: [C1] pp.", tables, calculations=[c]).rejected
    assert public_question("Calculate 35.72 − 26.15")


async def test_assumptions_one_round_no_db_and_no_prior_scope(synthetic: Callable) -> None:
    service = agent(
        dict(goals=["volume"], queries=[{}]),
        dict(answer="[E1.total] requests."),
        dict(
            goals=["share"],
            answer="按假设，占比为 [C1]。",
            calculations=[dict(op="percent", args=[20000, 100000])],
        ),
        dict(goals=["discussion"], answer="The increase is 9.57 percentage points."),
        dict(goals=["discussion"], answer="The mean of 2 and 3 is 2.5."),
    )
    session = ids()
    a = await service.run(Ask(message="Total?"), synthetic, **session)
    for text, want in [
        ("假设布鲁克林有10万条投诉，其中2万条是停车问题，占比是多少？", "20%"),
        (
            "Suppose a share increases from 26.15% to 35.72%. "
            "How many percentage points does it increase?",
            "9.57",
        ),
        ("Find the mean of 2 and 3.", "2.5"),
    ]:
        a = await service.run(Ask(message=text, parent=a.parent), synthetic, **session)
        assert a.status == "success" and want in a.answer and not a.evidence
        assert a.execution.model_calls == 1 and not a.execution.operations
        assert not service.provider.seen[-1].evidence
    assert public_question("Calculate 12.5 / 2.5")


async def test_local_omission_keeps_valid_facts_chart_and_explanation(synthetic: Callable) -> None:
    service = agent(
        dict(goals=["geography"], queries=[dict(group_by=["borough"])]),
        dict(
            answer="Queens recorded [E1.1.count] reports. "
            "Bronx recorded 999 reports. Reporting can vary.",
            views=[dict(kind="bar", source="E1")],
        ),
    )
    r = await service.run(Ask(message="Compare the boroughs."), synthetic)
    assert r.answer == "Queens recorded 8 reports. Reporting can vary."
    assert r.status == "partial" and r.execution.removed_claims == 1 and len(r.views) == 1
    assert (
        r.execution.repairs == 0
        and r.execution.model_calls == 2
        and len(r.execution.operations) == 1
    )
    assert not r.execution.fallback


async def test_provider_failure_while_filling_another_goal_preserves_draft(
    synthetic: Callable,
) -> None:
    service = agent(
        dict(goals=["volume", "closure"], queries=[dict(closure=False)]),
        dict(answer="The count was [E1.total]. Reports can be selective."),
        LiveError("timeout"),
    )
    r = await service.run(Ask(message="Count and closure rate"), synthetic)
    assert r.status == "partial" and "selective" in r.answer and "10" in r.answer
    assert r.execution.unanswered == ["closure"] and not r.execution.fallback


async def test_recheck_binds_partition_and_population_but_doubt_reuses(synthetic: Callable) -> None:
    scope = dict(
        group_by=["borough", "month"],
        boroughs=["BROOKLYN", "QUEENS"],
        exclude=["Illegal Parking"],
        categories=["Rodent"],
        agencies=["DOHMH"],
        start="2025-01-01",
        end_inclusive="2025-02-28",
    )
    service = agent(
        dict(goals=["time"], queries=[scope]),
        dict(answer="Counts: [E1.1.count], [E1.2.count]."),
        dict(goals=["discussion"], answer="The first observation is [E1.1.count]."),
        dict(goals=["time"], queries=[{}]),
        dict(answer="Counts: [E2.1.count], [E2.2.count]."),
    )
    session = ids()
    a = await service.run(Ask(message="Look at those counts"), synthetic, **session)
    b = await service.run(
        Ask(message="Could that be wrong?", parent=a.parent), synthetic, **session
    )
    assert b.execution.evidence_reuse == ["E1"] and not b.execution.operations
    c = await service.run(
        Ask(message="Recheck that result.", parent=b.parent), synthetic, **session
    )
    assert len(c.execution.operations) == 1 and c.evidence[0].query == Query(**scope)
    assert "group_by" in c.execution.scope_repairs[0]


def test_paired_recheck_and_series() -> None:
    o = objective("September to October increase by borough")
    original = Query(
        group_by=["borough"],
        categories=["HEAT/HOT WATER"],
        baseline=o.comparison.before,
        **o.comparison.after.model_dump(),
    )
    o.mode = "recheck"
    o.inherit(original, "")
    o.remeasure = [original]
    changed = original.model_copy(
        update={"group_by": ["agency"], "categories": [], "start": "2025-09-01"}
    )
    assert constrain(changed, o)[0] == original
    series = objective("Monthly shares in April, May and June 2025")
    assert (
        not series.comparison
        and series.period.start == "2025-04-01"
        and series.period.end_inclusive == "2025-06-30"
    )
    pair = objective("September versus October in the Bronx")
    action = aligned_pair(dict(group_by=["category"], top=5), pair, ["rank_change"])
    q = Query.model_validate(action)
    assert q.leaders == 5 and q.baseline == pair.comparison.before and q.start == "2025-10-01"


async def test_row_recall_and_derived_share_gap(synthetic: Callable) -> None:
    s = agent(
        dict(goals=["mix"], queries=[dict(group_by=["category"], boroughs=["BRONX"])]),
        dict(answer="Rodent [E1.1.share], Mold [E1.2.share]."),
        dict(
            goals=["comparison", "share"],
            answer="The difference is [C1] percentage points.",
            calculations=[dict(op="subtract", args=["E1.1.share", "E1.2.share"])],
        ),
    )
    session = ids()
    first = await s.run(Ask(message="Bronx category mix"), synthetic, **session)
    second = await s.run(
        Ask(message="How many percentage points apart are those shares?", parent=first.parent),
        synthetic,
        **session,
    )
    assert second.status == "success" and "60" in second.answer and not second.execution.operations
    assert second.calculations[0].refs == ["E1.1.share", "E1.2.share"]


async def test_approved_per_turn_profiles_preserve_conversation(synthetic: Callable) -> None:
    seen = []

    async def handler(req: httpx.Request) -> httpx.Response:
        body = json.loads(req.content)
        data = json.loads(body["messages"][1]["content"])
        assert "profile" not in data and "reasoning_content" not in str(data)
        seen.append((body["model"], body["thinking"]["type"], body.get("reasoning_effort")))
        reply = (
            dict(goals=["volume"], answer="[E1.total] requests.")
            if data["evidence"]
            else dict(goals=["volume"], queries=[{}])
        )
        return response(text=json.dumps(reply), model=body["model"])

    base = DeepSeek("deepseek-flash", transport=httpx.MockTransport(handler))
    s = Analyst(base, lambda _: None, policy=Policy(), campaign_id="test")
    session = ids()
    parent = None
    for profile in ["fast", "deep", "thinking", "adaptive"]:
        question = "What was that total?" if parent else "Total?"
        assert base.for_question(question, profile).approved_profile(
            Brief(question=question, context=Context(), evidence=[], objectives=[])
        )
        r = await s.run(Ask(message=question, parent=parent, profile=profile), synthetic, **session)
        assert r.status == "success" and "10" in r.answer
        assert r.execution.profile == profile and len(r.execution.operations) == int(parent is None)
        parent = r.parent
    assert [a[1] for a in seen] == ["disabled", "disabled", "enabled", "enabled", "disabled"]
    assert seen[2] == ("deepseek-v4-pro", "enabled", "high") and seen[3][0] == "deepseek-flash"
    assert base.profile == "fast"
    for extra in [
        dict(profile="other"),
        dict(url="http://localhost"),
        dict(model="deepseek-flash"),
        dict(reasoning="max"),
    ]:
        with pytest.raises(ValidationError):
            Ask(message="test", **extra)
