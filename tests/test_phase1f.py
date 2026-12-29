"""Semantic acceptance: a valid SQL result is not a sufficient answer."""

import json
from collections.abc import Callable
from dataclasses import replace

import pytest

from backend.app.ai import semantic
from backend.app.ai.decisions import Ask, Trace
from backend.app.ai.decomposition import decompose
from backend.app.ai.grounding import bind
from backend.app.ai.investigations import Finding, Investigation, check_contrast, retire
from backend.app.ai.meaning import (
    PARKING,
    constrain,
    delivery_issue,
    objective,
    preserve_measure,
    window,
)
from backend.app.ai.metrics import check_series, resolve
from backend.app.ai.resources import identifier
from backend.app.ai.semantic import Contrast, InvalidAction, Query, Row, Table, contrast, summarize
from evaluation.ai.reliability import evaluate, evidence
from tests.test_analyst import agent
from tests.test_analyst import synthetic as synthetic

HEAT = "HEAT/HOT WATER"
BEFORE = {"start": "2025-09-01", "end_inclusive": "2025-09-30"}
AFTER = {"start": "2025-10-01", "end_inclusive": "2025-10-31"}
PLACES = ["BROOKLYN", "QUEENS"]


def test_adversarial_sentences_and_paraphrases() -> None:
    results = evaluate()
    # 1H checks measured contradictions, not general rules for designing a study.
    # Keep all positive cases and all factual negatives, including causal claims
    # presented as observed results. Cases 41/42 are methodological advice only.
    assert results["pairs"] >= 44
    assert not [e for e in results["errors"] if e[2] or e[0] not in {41, 42}]
    assert bind(
        "Not just in volume, but the share gap is far wider than the volume gap.", evidence()
    ).rejected


@pytest.mark.parametrize(
    ("message", "kind", "a", "b"),
    [
        ("September to October change", "mom", "09-01", "10-01"),
        ("只看HEAT/HOT WATER，分析九月到十月各区对投诉增量的贡献。", "mom", "09-01", "10-01"),
        ("十月比九月增量如何？", "mom", "09-01", "10-01"),
        ("Compare July with cumulative July through August", "period_cumulative", "07-01", "07-01"),
        ("对比五月和五月到六月的累计", "period_cumulative", "05-01", "05-01"),
        ("January–March vs January–October", "subset", "01-01", "01-01"),
        (
            "January to May versus January to July cumulative",
            "cumulative_cumulative",
            "01-01",
            "01-01",
        ),
        ("Q2 vs Q3 2025", "qoq", "04-01", "07-01"),
        ("第一季度到第二季度变化", "qoq", "01-01", "04-01"),
        ("October 2025 year over year", "yoy", "10-01", "10-01"),
        ("January vs March", "period", "01-01", "03-01"),
        (
            "Compare 2025-04-02 through 2025-04-08 vs 2025-04-05 through 2025-04-15",
            "period",
            "04-02",
            "04-05",
        ),
    ],
)
def test_user_side_comparison_not_endpoint_union(message: str, kind: str, a: str, b: str) -> None:
    o = objective(message)
    c = o.comparison
    assert c and c.kind == kind and c.before.start.endswith(a) and c.after.start.endswith(b)
    if c.kind == "yoy":
        assert c.before.start[:4] == "2024"
    proposed = Query(
        group_by=["borough"], baseline=BEFORE, start="2025-09-01", end_inclusive="2025-10-31"
    )
    repaired, _ = constrain(proposed, o)
    assert window(repaired) == c.after and repaired.baseline == c.before
    check_contrast(o, c.before, c.after, "count")
    with pytest.raises(InvalidAction):
        check_contrast(o, c.after, c.before, "count")


def test_joint_scope_cannot_be_assembled_from_unrelated_tables() -> None:
    a = Table(id="E1", query=Query(**BEFORE, boroughs=["QUEENS"]))
    b = Table(id="E2", query=Query(**AFTER, boroughs=["BROOKLYN"]))
    c = Table(id="E3", query=Query(**AFTER, boroughs=["QUEENS"]))
    d = Table(id="E4", query=Query(**BEFORE, boroughs=["BROOKLYN"]))
    assert delivery_issue(objective("October in Queens"), [a, b], [])
    assert delivery_issue(objective("September vs October"), [a, b], [])
    pair = objective("Compare Brooklyn and Queens: September vs October")
    assert delivery_issue(pair, [a, b, c], [])
    assert not delivery_issue(pair, [a, b, c, d], [])
    assert not delivery_issue(objective("October in Queens"), [b, c], [])


def test_default_disjointness_and_cumulative_permission() -> None:
    query = Query(
        group_by=["category"], baseline=BEFORE, start="2025-09-01", end_inclusive="2025-10-31"
    )
    with pytest.raises(InvalidAction):
        constrain(query, objective("Look at differences"))
    restricted = objective("September to October change")
    assert delivery_issue(restricted, [Table(id="E1", query=query)], [])
    assert constrain(query, objective("September versus September–October cumulative")) == (
        query,
        [],
    )
    assert objective("Show monthly requests from March to June").comparison is None
    assert objective("Change to January through March").period.end_inclusive == "2025-03-31"


def test_endpoint_reversal_is_not_a_valid_paraphrase() -> None:
    comp = objective("September vs October").comparison
    tables = [
        Table(id="E1", query=Query(**BEFORE), total=31),
        Table(id="E2", query=Query(**AFTER), total=92),
    ]
    assert bind("Reports fell from [E2.total] to [E1.total].", tables, comp).rejected
    assert not bind("Reports grew from [E1.total] to [E2.total].", tables, comp).rejected


def test_inclusion_denominator_and_grain_not_model_defaults() -> None:
    o = objective("Only residential noise: monthly share of all requests in Queens in Q1")
    q, fields = constrain(Query(group_by=["week"], categories=["Noise - Commercial"]), o)
    assert q.group_by == ["month", "category"] and q.all_categories_base
    assert q.boroughs == ["QUEENS"] and q.categories == ["Noise - Residential"]
    assert q.end_inclusive == "2025-03-31" and "all_categories_base" in fields
    with pytest.raises(InvalidAction):
        check_contrast(o, window(q), window(q), "count")
    o = objective("Compare Brooklyn and Queens category mix")
    q, _ = constrain(Query(group_by=["category", "borough"]), o)
    assert q.group_by == ["borough", "category"] and q.boroughs == PLACES


def test_typed_identities_and_provenance() -> None:
    tables = evidence()
    share = resolve(tables, "E1.1.share")
    level = resolve(tables, "E2.2.before_share")
    gap = resolve(tables, "E2.2.share_delta")
    net = resolve(tables, "E2.1.contribution")
    assert share.denominator == 10000 and share.numerator == 2615 and share.unit == "percent"
    assert share.scope.facet("category") == ("Noise - Residential",)
    assert share.base.facet("borough") == ("BRONX",) and not share.base.facet("category")
    assert level.scope.dates.start == "2025-02-01" and gap.before == level.scope
    assert gap.after.dates.start == "2025-03-01" and gap.unit == "pp"
    assert net.denominator == 10000 and net.inputs == ("E2.1.delta", "E2.1.net")
    assert net.origin == "derived" and net.edition == tables[1].edition
    assert resolve(tables, "E2.2.rank_delta").unit == "places"
    comp = contrast(Contrast(before="E1.1", after="E5.1", metric="share"), tables, "E6")
    tables.append(comp)
    diff = resolve(tables, "E6.1.delta")
    assert (
        diff.unit == "pp"
        and diff.before.exclude == ()
        and diff.after.exclude == ("Illegal Parking",)
    )
    assert resolve(tables, "E6.1.change").unit == "percent"
    assert bind("From [E6.1.before] to [E6.1.after].", tables).text == "From 26.15% to 29.27%."
    assert bind("Change [E6.1.delta]%.", tables).rejected
    assert not bind("Gap [E6.1.delta] percentage points.", tables).rejected


def test_temporal_contrast_compares_the_observed_subgroup_and_base() -> None:
    tables = evidence()
    prior = resolve(tables, "E2.1.before_share")
    current = resolve(tables, "E2.1.share")
    check_series(prior, current)
    with pytest.raises(InvalidAction, match="same subgroup"):
        check_series(prior, resolve(tables, "E2.2.share"))
    with pytest.raises(InvalidAction, match="denominator"):
        check_series(prior, replace(current, base=replace(current.base, boroughs=("BRONX",))))
    with pytest.raises(InvalidAction, match="same subgroup"):
        check_series(prior, replace(current, scope=replace(current.scope, agencies=("HPD",))))


def test_rate_contrast_and_clipped_intervals() -> None:
    table = Table(
        id="E1", query=Query(group_by=["month"], start="2025-09-27", end_inclusive="2025-10-02")
    )
    summarize(table, [Row(labels=["2025-09-01"], count=8), Row(labels=["2025-10-01"], count=10)])
    result = contrast(Contrast(before="E1.1", after="E1.2", metric="daily"), [table], "E2")
    m = resolve([table, result], "E2.1.delta")
    assert m.value == 3 and m.unit == "requests/day" and m.before.dates.start == "2025-09-27"
    assert m.after.dates.end_inclusive == "2025-10-02"


def test_unsupported_sums_and_persistent_rank_not_proven_by_a_valid_cell() -> None:
    tables = evidence()
    prose = bind(
        "布朗克斯贡献[E2.1.contribution]，皇后区贡献[E2.3.contribution]。两者合计已超过全市净增。",
        tables,
    )
    assert len(prose.references) == 2 and prose.rejected == 1
    assert bind("住宅噪音仍然是第一，占[E1.1.share]。", tables).rejected
    assert (
        bind(
            "The share rose from [E2.1.before_share] to [E2.1.share]. It was diluted.", tables
        ).rejected
        == 1
    )


def test_temporal_allocation_is_not_local_share_or_persistence() -> None:
    survey = evidence()[0]
    q = Query(categories=["Illegal Parking"], group_by=["borough", "quarter"])
    local = preserve_measure(q, [survey])
    assert local.group_by == ["borough", "quarter", "category"] and local.all_categories_base
    t = Table(id="E6", query=q)
    summarize(
        t,
        [
            Row(labels=["BRONX", "2025-01-01"], count=20),
            Row(labels=["BRONX", "2025-04-01"], count=40),
        ],
    )
    assert bind("In Q1, [E6.1.share] of local requests.", [t]).rejected
    assert bind("In Q1, [E6.1.share] of the selected parking reports were filed.", [t]).text
    assert delivery_issue(
        objective("Check whether the local concentration persists."),
        [survey, t],
        ["E1.3.share", "E6.1.share"],
    )
    assert bind("Illegal Parking is unique to the Bronx.", [survey]).rejected
    assert bind(
        "Illegal Parking has a higher share than HEAT/HOT WATER in the Bronx.", [survey]
    ).rejected
    assert not bind(
        "Illegal Parking has a lower share than HEAT/HOT WATER in the Bronx.", [survey]
    ).rejected
    assert bind("The Bronx share declined.", [evidence()[1]]).rejected
    assert bind(
        "Queens had [E9.total] requests.", [Table(id="E9", query=Query(), total=120)]
    ).rejected
    with pytest.raises(InvalidAction):
        constrain(Query(group_by=["quarter"]), objective("September vs October change"))


def test_filter_modes_replace_append_and_remove() -> None:
    source = Query(
        boroughs=PLACES, group_by=["borough", "category"], exclude=["Mold"], agencies=["HPD"]
    )
    for text, expected in [
        ("Also exclude Illegal Parking", ["Mold", "Illegal Parking"]),
        ("Only exclude Illegal Parking", ["Illegal Parking"]),
        ("取消排除", []),
    ]:
        o = objective(text)
        o.mode = "modify"
        o.inherit(source, text)
        result, _ = constrain(Query(group_by=["borough", "category"]), o)
        assert (
            result.exclude == expected and result.boroughs == PLACES and result.agencies == ["HPD"]
        )


def local_data(_: object, q: Query, eid: str) -> Table:
    table = Table(id=eid, query=q)
    if q.group_by == ["borough"] and q.baseline:
        decompose(
            table,
            [Row(labels=["BRONX"], count=11), Row(labels=["QUEENS"], count=2)],
            [Row(labels=["BRONX"], count=15), Row(labels=["QUEENS"], count=3)],
        )
    elif q.group_by == ["borough", "category"]:
        summarize(
            table,
            [
                Row(labels=[b, c], count=n)
                for b in q.boroughs
                for c, n in [("Mold", 5), ("Rodent", 9)]
            ],
        )
    else:
        summarize(table, [Row(count=14)])
    return table


def ids() -> dict:
    return {"session_id": identifier(), "conversation_id": identifier()}


@pytest.mark.anyio
async def test_scope_repair_before_dispatch_no_bad_period_ever_read(
    synthetic: Callable, monkeypatch: pytest.MonkeyPatch
) -> None:
    seen = []

    def read(c: object, q: Query, eid: str) -> Table:
        seen.append(q)
        return local_data(c, q, eid)

    monkeypatch.setattr(semantic, "aggregate", read)
    service = agent(
        dict(
            goals=["drivers"],
            queries=[
                dict(
                    start="2025-09-01",
                    end_inclusive="2025-10-31",
                    baseline=BEFORE,
                    group_by=["borough"],
                    categories=[HEAT, "Non-Residential Heat"],
                )
            ],
        ),
        dict(
            sources=["E1"],
            answer="[E1.before_total] → [E1.total], net [E1.net]. "
            "Bronx contributed [E1.1.contribution].",
        ),
    )
    reply = await service.run(
        Ask(
            message="Only HEAT/HOT WATER: contributions by borough to the increase "
            "from September to October."
        ),
        synthetic,
    )
    assert len(seen) == 1 and seen[0].categories == [HEAT] and seen[0].start == AFTER["start"]
    assert reply.status == "success" and reply.execution.scope_repairs == [["categories", "start"]]
    assert reply.execution.model_calls == 2 and "net 5" in reply.answer


@pytest.mark.anyio
async def test_branch_local_multi_investigation_scope_chart_and_recheck(
    synthetic: Callable, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(semantic, "aggregate", local_data)
    area = dict(group_by=["borough", "category"])
    pair = dict(group_by=["borough"], baseline=BEFORE, **AFTER, categories=[HEAT])

    def mix(i: int) -> dict:
        return dict(
            goals=["mix"],
            sources=["E1", f"E{i}"],
            answer=f"Brooklyn Rodent [E{i}.1.share]. Queens Rodent [E{i}.3.share].",
            views=[
                dict(source="E1", kind="table"),
                dict(source=f"E{i}", kind="composition", metric="share"),
            ],
        )

    def query(q: dict) -> dict:
        return dict(goals=["mix"], queries=[q])

    service = agent(
        dict(goals=["drivers"], queries=[pair]),
        dict(answer="Bronx [E1.1.contribution].", sources=["E1"]),
        query(area),
        {**mix(2), "sources": ["E2"]},
        query(area),
        {**mix(3), "sources": ["E3"]},
        dict(goals=["discussion"], answer="A local denominator.", purpose="discuss"),
        query(dict(area, boroughs=["BRONX"])),
        {**mix(4), "sources": ["E4"]},
        dict(
            goals=["discussion"],
            purpose="discuss",
            answer="Bronx [E1.1.contribution].",
            sources=["E1"],
            views=[dict(source="E1", kind="table")],
        ),
        dict(goals=["drivers"], queries=[pair]),
        dict(answer="Net [E5.net]. Bronx [E5.1.contribution].", sources=["E5"]),
    )
    identity = ids()
    parent = None
    turns = []
    for question in [
        "HEAT/HOT WATER September to October contributions by borough",
        "Brooklyn and Queens composition",
        "Exclude parking",
        "Why?",
        "改为第一季度",
        "回到先前的供暖增量分析，刚才各区的贡献率怎么看？",
        "Recheck the earlier heating contribution",
    ]:
        r = await service.run(Ask(message=question, parent=parent), synthetic, **identity)
        turns.append(r)
        parent = r.parent
    assert not service.provider.seen[2].evidence
    assert [t.execution.investigation for t in turns] == [1, 2, 2, 2, 2, 1, 1]
    assert all(t.status == "success" for t in turns)
    assert all(v.source == "E4" for v in turns[4].views) and not turns[5].views
    q = turns[4].evidence[0].query
    assert q.boroughs == PLACES and q.exclude == PARKING and q.end_inclusive == "2025-03-31"
    assert turns[5].execution.evidence_reuse == ["E1"] and not turns[5].execution.tool_calls
    assert "E1" in turns[6].execution.superseded and not turns[6].execution.evidence_reuse
    payload = json.loads(service.provider.seen[4].payload("deepseek-flash"))["messages"][1][
        "content"
    ]
    assert "rows" not in json.loads(payload)["evidence"][0] and turns[1].answer not in payload
    assert len(service.memory.entries[turns[4].parent].archive) == 2


@pytest.mark.anyio
async def test_explanation_about_equal_effects_is_not_an_edit(
    synthetic: Callable, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(semantic, "aggregate", local_data)
    service = agent(
        dict(goals=["mix"], queries=[dict(group_by=["borough", "category"])]),
        dict(
            answer="Brooklyn Rodent [E1.1.share]. Queens Rodent [E1.3.share].",
            views=[dict(kind="composition", source="E1", metric="share")],
        ),
        dict(goals=["discussion"], purpose="discuss", answer="并非必须同步。"),
    )
    session = ids()
    a = await service.run(
        Ask(message="Brooklyn and Queens local mix, text only."), synthetic, **session
    )
    b = await service.run(
        Ask(message="为什么各区不必有完全相同的变化幅度？不用图。", parent=a.parent),
        synthetic,
        **session,
    )
    assert a.status == "success" and not a.views
    assert b.status == "success" and b.execution.relation == "discuss"
    assert not b.views and not b.execution.tool_calls


@pytest.mark.anyio
async def test_general_discussion_does_not_reactivate_unrelated_evidence(
    synthetic: Callable,
) -> None:
    service = agent(
        dict(goals=["volume"], queries=[{}]),
        dict(answer="Total [E1.total]."),
        dict(
            goals=["discussion"],
            purpose="discuss",
            topics=["quality"],
            answer="Reporting can be selective.",
        ),
        dict(goals=["discussion"], purpose="discuss", answer="Not everyone files reports."),
    )
    session = ids()
    a = await service.run(Ask(message="Total?"), synthetic, **session)
    b = await service.run(
        Ask(message="New topic: can reports measure quality?", parent=a.parent),
        synthetic,
        **session,
    )
    c = await service.run(Ask(message="Why?", parent=b.parent), synthetic, **session)
    assert not c.evidence and not service.provider.seen[-1].evidence
    assert service.provider.seen[-1].context.discussion_topics == ["quality"]


@pytest.mark.anyio
async def test_revalidate_historical_semantics_withdraw_and_recompute(
    synthetic: Callable, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(semantic, "aggregate", local_data)
    bad = dict(
        baseline=BEFORE,
        start=BEFORE["start"],
        end_inclusive=AFTER["end_inclusive"],
        group_by=["borough"],
    )
    action = dict(goals=["drivers"], queries=[bad])
    result = dict(answer="Bronx [E1.1.contribution].")
    service = agent(action, result, action, dict(answer="Bronx [E2.1.contribution]."))
    identity = ids()
    first = await service.run(
        Ask(message="September vs September–October cumulative contributions by borough"),
        synthetic,
        **identity,
    )
    # Simulate a historical version whose interpretation and stored scope disagree.
    store = service.memory.entries
    memory = store[first.parent]
    original = memory.archive[0]
    root = replace(original, objective=objective("September to October increase by borough"))
    linked = Investigation(
        2,
        root.objective,
        None,
        root.context,
        (),
        (Finding("linked", (), (root.findings[0].id,)),),
        "success",
    )
    store[first.parent] = replace(memory, archive=(root, linked))
    r = await service.run(
        Ask(message="What about that?", parent=first.parent), synthetic, **identity
    )
    assert "Correction:" in r.answer and {"E1", "linked"} <= set(r.execution.invalidated)
    assert r.status == "success" and r.evidence[0].query.start == "2025-10-01"
    assert r.execution.evidence_reuse == [] and not service.provider.seen[2].evidence
    assert len(store[r.parent].archive) == 1 and len(store[first.parent].archive) == 2
    assert not retire((original,), original, True, Trace(run_id="test", model="test"))
