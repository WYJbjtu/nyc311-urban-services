"""Independent obligations, state transitions, computation and presentation boundaries."""

import json
from collections.abc import Callable

import pytest
from pydantic import ValidationError

from backend.app.ai.decisions import Ask, Decision, View, public_question
from backend.app.ai.decomposition import decompose
from backend.app.ai.grounding import bind, check_scope, views
from backend.app.ai.objectives import suggestion
from backend.app.ai.resources import identifier
from backend.app.ai.semantic import InvalidAction, Query, Row, Table, refine, summarize
from tests.test_analyst import agent, fixture
from tests.test_analyst import synthetic as synthetic

OLD = {"start": "2025-01-01", "end_inclusive": "2025-01-31"}
NEW = {"start": "2025-02-01", "end_inclusive": "2025-02-28"}


def paired(**kw: object) -> Table:
    return Table(id="E2", query=Query(**NEW, baseline=OLD, group_by=["borough", "category"], **kw))


def rows(items: list[tuple[str, str, int]]) -> list[Row]:
    return [Row(labels=[b, c], count=n) for b, c, n in items]


def test_decomposition_full_population_before_top_and_signed_offsets() -> None:
    t = paired(top=2)
    left = [("BRONX", "Rodent", 26), ("BRONX", "Mold", 10), ("BRONX", "Noise", 4)]
    right = [("BRONX", "Rodent", 16), ("BRONX", "Mold", 25), ("BRONX", "Noise", 4)]
    decompose(t, rows(left), rows(right))
    a, b = t.rows
    assert t.truncated and t.total == 45 and t.before_total == 40
    assert (a.before, a.count, a.delta, a.net, a.contribution) == (10, 25, 15, 5, 300)
    assert (a.before_rank, a.rank, a.rank_delta, a.share_delta) == (2, 1, 1, 30.56)
    assert b.net == 5 and b.contribution == -200 and b.change == -38.46
    assert (
        bind("[E2.before_total] to [E2.total], [E2.1.contribution].", [t]).text == "40 to 45, 300%."
    )
    assert not bind("increased by [E2.2.delta]", [t]).text
    assert bind("It fell by [E2.2.delta].", [t]).text == "It changed by -10."
    assert check_scope("between January and February 2025", [t]) is None


def test_top_is_not_a_denominator_and_calendar_limit_is_explicit() -> None:
    t = fixture(Query(group_by=["category"], top=1))
    assert "BEFORE" in t.public()["denominator"]
    assert bind("分母为前五名。", [t]).rejected
    assert bind("经 top 截断后的构成。", [t]).rejected
    assert bind("The denominator is the top five.", [t]).rejected
    assert bind("The highest month of the year.", [t]).text.endswith("of the observation window.")
    assert (
        bind("[E1.1.count] / [E1.1.base] × 100% = [E1.1.share]", [t]).text == "8 / 10 × 100% = 80%"
    )


def test_zero_net_and_new_and_missing_categories_do_not_get_invented_ranks() -> None:
    t = paired()
    decompose(t, rows([("QUEENS", "Noise", 4)]), rows([("QUEENS", "Mold", 4)]))
    first, second = t.rows
    assert first.before == 0 and first.change is first.ratio is first.before_rank is None
    assert second.count == 0 and second.rank is None and second.change == -100
    assert all(r.contribution is None and r.rank_delta is None for r in t.rows)
    assert not bind("[E2.1.contribution]", [t]).text


def test_alignment_partitions_ties_and_share_shift() -> None:
    t = paired(order="share_shift", top=1)
    decompose(
        t,
        rows([("QUEENS", "Mold", 4), ("BRONX", "Mold", 12)]),
        rows([("QUEENS", "Noise", 4), ("BRONX", "Mold", 3)]),
    )
    assert t.ties_cut and t.rows[0].net == -9 and t.rows[0].contribution == 100
    assert t.rows[1].net == 0 and t.rows[1].share_delta == 100
    assert t.rows[1].before_base == 4


def test_day_adjustment_only_within_confirmed_clipped_buckets() -> None:
    t = Table(
        id="E1", query=Query(group_by=["month"], start="2025-01-30", end_inclusive="2025-02-04")
    )
    summarize(t, [Row(labels=["2025-01-01"], count=8), Row(labels=["2025-02-01"], count=12)])
    assert [(r.daily, r.days) for r in t.rows] == [(4, 2), (3, 4)]
    assert not bind("1月为[E1.2.daily]。", [t]).text
    assert not bind("[E1.2.count]%", [t]).text
    assert not bind("[E1.1.share] hours", [t]).text
    assert bind("2月为[E1.2.daily]。", [t]).text == "2月为3。"
    assert check_scope("第一季度", [t])
    t.rows[0].p75 = 20
    assert bind("Upper quartile [E1.1.p75] hours.", [t]).text.endswith("20 hours.")


@pytest.mark.parametrize(
    "args",
    [
        dict(group_by=["week"]),
        dict(group_by=[]),
        dict(group_by=["agency"], closure=True),
        dict(group_by=["agency"], baseline=NEW),
        dict(group_by=["category"], order="SQL"),
        dict(revise="E1", focus="E2.1"),
    ],
)
def test_unexecutable_pairs(args: dict) -> None:
    with pytest.raises(ValidationError):
        Query(**{**NEW, "baseline": OLD, **args})


def test_revision_revalidates_inherited_filters_and_immutable_inputs() -> None:
    original = Query(
        group_by=["category"], boroughs=["BRONX"], districts=[201], top=3, exclude=["Mold"]
    )
    original_key = original.key()
    source = Table(id="E1", query=original)
    revised = refine(Query(revise="E1", **NEW), [source])
    assert (
        revised.end_inclusive == "2025-02-28" and revised.exclude == ["Mold"] and revised.top == 3
    )
    assert original.key() == original_key and not revised.revise
    assert not refine(Query(revise="E1", exclude=[]), [source]).exclude
    with pytest.raises(ValidationError):
        refine(Query(revise="E1", boroughs=["QUEENS"]), [source])
    with pytest.raises(ValidationError):
        refine(Query(revise="E1", categories=["Mold"]), [source])
    with pytest.raises(InvalidAction):
        refine(Query(revise="E99"), [source])


def test_chart_semantics_and_edits_are_evidence_bound() -> None:
    t = fixture(Query(group_by=["borough", "category"]))
    valid = [
        View(source="E1", kind="composition", metric="share"),
        View(source="E1", kind="grouped"),
    ]
    invalid = [
        View(source="E1", kind="composition"),
        View(source="E1", kind="bar"),
        View(source="E1", kind="line"),
        View(source="E9", kind="table"),
    ]
    d = Decision(goals=["mix"], answer="Compare.", views=[*valid, *invalid])
    assert views(d, [t]) == valid
    t.coverage = "partial"
    assert not views(d, [t])
    assert suggestion("How did that mix change?", [t])
    for text in ["An assertion.", "Was it 78%?", "Visit https://example.com?", "Read /root/files?"]:
        assert not suggestion(text, [t])
    assert public_question("Compare boroughs\nand closure times")
    assert not public_question("123\nBroadway")
    assert public_question("How many percentage points did the share change?")
    assert not public_question("Show raw points or point locations")


@pytest.mark.anyio
async def test_investigation_must_get_past_first_inventory(synthetic: Callable) -> None:
    service = agent(
        dict(goals=["discovery", "geography"], queries=[{"group_by": ["borough"]}]),
        dict(goals=["geography"], sources=["E1"], answer="Queens [E1.1.count]."),
        dict(goals=["mix"], queries=[{"focus": "E1.1", "group_by": ["category"]}]),
        dict(
            goals=["mix"], sources=["E1", "E2"], answer="Queens [E1.1.count]. Rodent [E2.1.share]."
        ),
    )
    r = await service.run(Ask(message="Investigate a pattern"), synthetic)
    assert r.status == "success" and r.execution.revisions == 1 and r.execution.repairs == 1
    assert service.provider.seen[2].still_needed == ["discovery"]
    assert r.execution.timeline[-1]["inputs"] == ["E1.1"]
    assert r.execution.delivered_by["discovery"] == ["E1", "E2"]
    assert r.evidence[1].query.boroughs == ["QUEENS"]


@pytest.mark.anyio
async def test_bad_sibling_redaction_and_correction_without_reread(synthetic: Callable) -> None:
    service = agent(
        dict(
            goals=["time", "geography"],
            queries=[{"group_by": ["month"]}, {"private-unknown": "not-for-feedback"}],
        ),
        dict(goals=["geography"], queries=[{"group_by": ["borough"]}]),
        dict(answer="[E1.1.count] to [E1.2.count]. Queens [E2.1.count].", sources=["E1", "E2"]),
    )
    r = await service.run(Ask(message="Look at two dimensions."), synthetic)
    assert r.status == "success" and len(r.execution.operations) == 2
    assert r.execution.recovery[0].resolved
    payload = service.provider.seen[1].payload("deepseek-flash").decode()
    for token in ["not-for-feedback", "private-unknown"]:
        assert token not in payload and token not in r.execution.model_dump_json()


@pytest.mark.anyio
async def test_conceptual_followup_uses_typed_subjects_not_previous_text(
    synthetic: Callable,
) -> None:
    service = agent(
        dict(
            goals=["discussion"],
            topics=["quality", "reporting_bias", "unsafe-payload"],
            answer="A reporting system is not a quality measure.",
        ),
        dict(
            goals=["explanation"], purpose="discuss", answer="Coverage and reporting bias matter."
        ),
    )
    ids = dict(session_id=identifier(), conversation_id=identifier())
    first = await service.run(
        Ask(message="What can reports tell me about living conditions?"), synthetic, **ids
    )
    second = await service.run(Ask(message="Why is that?", parent=first.parent), synthetic, **ids)
    assert second.status == "success" and second.execution.tool_calls == 0
    brief = service.provider.seen[-1]
    assert brief.context.discussion_topics == ["quality", "reporting_bias"]
    assert "unsafe-payload" not in brief.payload("deepseek-flash").decode()
    assert first.answer not in brief.payload("deepseek-flash").decode()


@pytest.mark.anyio
async def test_analytical_landmark_survives_discussion_and_new_scope(synthetic: Callable) -> None:
    service = agent(
        dict(goals=["mix"], queries=[{"group_by": ["category"], "exclude": ["Noise"]}]),
        dict(goals=["mix"], answer="Rodent [E1.1.share].", sources=["E1"]),
        dict(purpose="discuss", goals=["discussion"], answer="Not a population rate."),
        dict(purpose="revise", goals=["volume"], queries=[{"revise": "E1", **NEW}]),
        dict(purpose="revise", goals=["mix"], answer="Rodent [E2.1.share].", sources=["E2"]),
    )
    ids = dict(session_id=identifier(), conversation_id=identifier())
    first = await service.run(Ask(message="Check the mix"), synthetic, **ids)
    second = await service.run(
        Ask(message="Explain the method", parent=first.parent), synthetic, **ids
    )
    assert second.execution.tool_calls == 0
    third = await service.run(
        Ask(message="Use February instead", parent=second.parent), synthetic, **ids
    )
    assert third.status == "success" and third.evidence[0].query.exclude == ["Noise"]
    assert third.execution.timeline[0]["inputs"] == ["E1"] and "mix" in third.execution.completed
    brief = service.provider.seen[-2]
    assert brief.context.investigations[0].cited_cells == ["E1.1.share"]
    wire = json.loads(brief.payload("deepseek-flash"))["messages"][1]["content"]
    for token in [first.answer, second.answer, first.parent, "Check the mix", "Explain the method"]:
        assert token not in wire
