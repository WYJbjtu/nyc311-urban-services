"""Regressions for conversation state, published measurements, and independent controls."""

import pytest
from pydantic import ValidationError

from backend.app.ai import decomposition, endpoints
from backend.app.ai.analyst import requested_views
from backend.app.ai.area_comparison import Criteria
from backend.app.ai.claims import local_count_scope, subperiod_scope
from backend.app.ai.contracts import Dates
from backend.app.ai.decision_checks import bind_limits, budget_edit, stated_budget
from backend.app.ai.decisions import (
    Brief,
    Context,
    Decision,
    Trace,
    View,
    investigate_further,
    response_language,
)
from backend.app.ai.housing import Housing
from backend.app.ai.interpret_results import (
    concentration,
    matched_groups,
    monthly_leads,
    regional,
    trend,
)
from backend.app.ai.investigations import Investigation, route
from backend.app.ai.meaning import Objective, dates, no_lookup, objective
from backend.app.ai.metrics import resolve
from backend.app.ai.privacy import public_question
from backend.app.ai.semantic import InvalidAction, Query, Row, Table, summarize
from backend.app.ai.transit_tools import Transit
from backend.app.schemas.research_metrics import MetricQuery


def test_language_and_history() -> None:
    assert response_language("Pratt Institute Brooklyn", "en", "zh") == "zh-CN"
    assert response_language("A / C", "en", "zh") == "zh-CN"
    assert response_language("What if I live alone?", "zh-CN", "zh") == "en"
    assert response_language("请用英文分析", "zh-CN", "zh") == "en"
    assert response_language("Explain this in Chinese", "en", "en") == "zh-CN"
    assert response_language("汇总 Queens", "en", "en") == "zh-CN"
    assert response_language("JFK", "en") == "en"
    assert response_language("改成总数，英文回答", "zh-CN") == "en"
    assert response_language("NASA", "en", "zh") == "zh-CN"


def test_provisional_explanation_retains_measurements() -> None:
    q = Query(group_by=["month"], categories=["Noise - Residential"])
    context = Context(active=1, previous_sources=["E1"])
    t = Table(id="E1", query=q, rows=[Row(labels=["2025-01-01"], count=20)])
    inv = Investigation(1, Objective(), q, context, (t,), (), "success")
    for text in ["检验你的解释，换个方法看看是否还成立。", "Test your explanation."]:
        assert investigate_further(text)
        s = route(text, (inv,), context, Trace(model="test", run_id="t"))
        assert s.selected and s.selected.id == 1 and s.evidence
    assert not investigate_further("只建议下一步如何继续调查。")


def test_budget_basis_and_edits() -> None:
    q = Transit(
        operation="compare",
        max_transfers=1,
        limit_min=45,
        criteria=Criteria(rent=True, budget=1900, people=2, bedrooms=[2]),
    )
    wrong = q.model_copy(
        update={"criteria": Criteria(rent=True, budget=300, budget_basis="household")}
    )
    a = bind_limits(wrong, "如果我每月多花300美元呢", q)
    assert a.criteria == q.criteria.model_copy(update={"budget": 2200})
    b = bind_limits(a, "Reduce my budget by 10%", a)
    assert b.criteria.budget == 1980
    c = bind_limits(b, "独住一居，保持预算，优先安静", b)
    assert c.criteria.people == 1 and c.criteria.bedrooms == [1] and c.criteria.order == "noise"
    assert c.criteria.budget == 1980 and c.limit_min == 45 and c.max_transfers == 1
    h = bind_limits(c, "家庭总预算每月3600美元", c)
    assert h.criteria.budget_basis == "household" and h.criteria.budget == 3600
    assert bind_limits(h, "Spend $300 more", h).criteria.budget == 3900
    assert budget_edit("通勤最多45分钟，最多换乘一次", 1900) is None
    assert stated_budget("my personal monthly budget is $1,900") == 1900
    assert budget_edit("change it to $300", 1900) is None
    with pytest.raises(InvalidAction):
        budget_edit("多花300美元", None)
    pending = endpoints.pending_limits("我个人每月预算1900美元", None)
    assert endpoints.pending_limits("再多花300美元", pending).criteria.budget == 2200


def test_daily_and_closure_do_not_use_count_changes() -> None:
    q = Query(start="2025-01-01", end_inclusive="2025-03-31", group_by=["month"], closure=True)
    t = Table(id="E1", query=q)
    summarize(
        t,
        [
            Row(labels=[f"2025-0{i}-01"], count=n, closed=k, closed_percent=round(100 * k / n, 2))
            for i, (n, k) in enumerate([(7114, 7000), (6411, 6400), (7988, 7960)], 1)
        ],
    )
    mid = t.rows[1]
    assert mid.delta == -703
    assert mid.daily_delta == pytest.approx(6411 / 28 - 7114 / 31, abs=1e-6)
    assert "下降" in trend(t, "daily", True)
    public = t.public("daily")
    assert "daily_delta" in public["columns"] and "delta" not in public["columns"]
    assert "rank" not in public["columns"] and "closed_percent" not in public["columns"]
    metric = resolve([t], "E1.2.closed_percent_delta")
    assert metric.unit == "pp" and metric.value == pytest.approx(100 * (6400 / 6411 - 7000 / 7114))
    assert metric.edition == t.edition and metric.before.dates.start == "2025-01-01"
    views = requested_views("表格和折线图", [t], [], [], Objective(metric="daily"))
    assert {(v.kind, v.metric) for v in views} == {("line", "daily"), ("table", "daily")}


def test_scoped_net_and_verified_aliases(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(decomposition, "research", lambda: True)
    monkeypatch.setattr(
        decomposition, "CATEGORIES", ["HEAT/HOT WATER", "Heat/Hot Water", "Elevator", "ELEVATOR"]
    )
    q = Query(
        group_by=["borough", "category"],
        baseline=Dates(start="2025-01-01", end_inclusive="2025-01-31"),
        start="2025-02-01",
        end_inclusive="2025-02-28",
    )
    t = Table(id="E1", query=q)
    labels = decomposition.canonical_labels(q)
    assert labels["Heat/Hot Water"] == "HEAT/HOT WATER" and "Elevator" not in labels
    raw = [
        Row(labels=["BRONX", "HEAT/HOT WATER"], count=10),
        Row(labels=["BRONX", "Noise - Residential"], count=2),
        Row(labels=["QUEENS", "Noise - Residential"], count=4),
    ]
    later = [
        Row(labels=["BRONX", "Heat/Hot Water"], count=2),
        Row(labels=["BRONX", "HEAT/HOT WATER"], count=2),
        Row(labels=["BRONX", "Noise - Residential"], count=6),
        Row(labels=["QUEENS", "Noise - Residential"], count=12),
    ]
    decomposition.decompose(t, raw, later)
    assert t.net == 6 and len(t.rows) == 3
    groups = {tuple(r["scope"]): r["net"] for r in t.public()["group_totals"]}
    assert groups == {("BRONX",): -2, ("QUEENS",): 8}
    summary, _ = regional(t, True)
    assert "布朗克斯 -2" in summary and "皇后区 +8" in summary
    assert later[0].labels[-1] == "Heat/Hot Water"


def test_verify_concentration_on_matched_months_only() -> None:
    pair = []
    for i, (year, counts) in enumerate([(2025, [40, 20]), (2026, [30, 100])], 1):
        q = Query(
            start=f"{year}-01-01",
            end_inclusive=f"{year}-02-28",
            group_by=["month"],
            categories=["Noise - Residential"],
        )
        t = Table(id=f"E{i}", query=q)
        summarize(t, [Row(labels=[f"{year}-0{n}-01"], count=k) for n, k in enumerate(counts, 1)])
        pair.append(t)
    assert "-10" in concentration(pair, True)[0]
    pair[0].query.boroughs = ["BRONX"]
    assert not concentration(pair, True)[0]


def test_hypothetical_does_not_override_privacy() -> None:
    text = "不要访问数据库，只是假设，合租每月1350美元，独住1840美元，一年能省多少？"
    assert public_question(text) and no_lookup(text)
    assert not public_question(text + "我的电话是212-555-0199")
    assert not public_question(text + " SELECT * FROM records")
    assert public_question("Compare 311 totals for street lighting")
    assert not public_question("311 totals for street lighting near 24 Maple Street")
    assert not public_question("311 Maple Street")


def test_native_grains() -> None:
    dates = {"start": "2025-01-01", "end": "2026-01-31"}
    MetricQuery(metric="requests", grain="year", **dates)
    MetricQuery(metric="per_home", grain="week", borough="BRONX", survey="five_year", **dates)
    for k in ["asking", "population", "temperature"]:
        with pytest.raises(ValidationError):
            MetricQuery(metric=k, grain="week", borough="BRONX", **dates)


def test_history_is_not_a_new_observation() -> None:
    q = Query(group_by=["month"], categories=["Rodent"])
    t = Table(id="E1", query=q, reused=True, rows=[Row(labels=["2025-01-01"], count=9)])
    brief = Brief(question="Test your explanation", objectives=[], context=Context(), evidence=[t])
    raw = brief.payload("test")
    assert b"execute a new test" in raw and b"measured outputs are ready" not in raw
    t.reused = False
    assert b"execute a new test" not in brief.payload("test")


def test_project_existing_counts_without_changing_scope() -> None:
    q = Query(start="2025-01-01", end_inclusive="2025-02-28", group_by=["month"], closure=True)
    t = Table(id="E1", query=q)
    summarize(
        t,
        [
            Row(labels=["2025-01-01"], count=35, hours=4),
            Row(labels=["2025-02-01"], count=34, hours=8),
        ],
    )
    context = Context(
        active=1, previous_sources=["E1"], views=[View(kind="line", metric="hours", source="E1")]
    )
    inv = Investigation(1, Objective(), q, context, (t,), (), "success")
    text = "改成每月请求总量"
    s = route(text, (inv,), context, Trace(model="test", run_id="t"))
    assert s.objective.mode == "recall" and s.objective.metric == "count"
    assert requested_views(text, [t], [], context.views, s.objective)[0].metric == "count"
    assert "hours" not in t.public("count")["columns"]
    assert objective("结案时间中位数").metric == "hours"
    assert bind_limits(Transit(operation="compare"), "通勤45分钟", None).limit_min == 45


def test_sparse_comparison_does_not_zero_fill_or_mix_selectors() -> None:
    a = Table(
        id="E1",
        query=Query(start="2025-01-01", end_inclusive="2025-03-31", group_by=["category"], top=2),
        truncated=True,
        rows=[Row(labels=["Rodent"], count=30), Row(labels=["Abandoned Vehicle"], count=50)],
    )
    b = Table(
        id="E2",
        query=Query(start="2026-01-01", end_inclusive="2026-03-31", group_by=["category"], top=2),
        truncated=True,
        rows=[Row(labels=["Rodent"], count=28), Row(labels=["Illegal Parking"], count=100)],
    )
    summary, refs = matched_groups([b, a], False)
    assert "-2" in summary and "truncated" in summary
    assert refs == ["E1.1.count", "E2.1.count"]
    b.query.agencies = ["HPD"]
    assert not matched_groups([a, b], False)[0]


def test_style_and_response_language_do_not_change_time_grain() -> None:
    q = Query(start="2025-01-01", end_inclusive="2025-02-28", group_by=["month"])
    t = Table(id="E1", query=q)
    summarize(t, [Row(labels=["2025-01-01"], count=35), Row(labels=["2025-02-01"], count=34)])
    context = Context(active=1, previous_sources=["E1"])
    inv = Investigation(1, Objective(), q, context, (t,), (), "success")
    text = "Show the daily mean as a table and a line chart. Answer in Chinese."
    s = route(text, (inv,), context, Trace(model="test", run_id="t"))
    assert s.objective.mode == "recall" and s.objective.metric == "daily"
    assert s.evidence[0].query.group_by == ["month"]


def test_subperiod_and_full_window_are_not_interchangeable() -> None:
    for phrase in ["全期共记录 ", "The grand total was ", "期间总计 "]:
        with pytest.raises(InvalidAction):
            subperiod_scope(phrase)
    subperiod_scope("2025年8月共记录 ")
    subperiod_scope("The highest month was ")
    subperiod_scope("全年最高值为 ")


def test_explicit_city_denominators_cannot_be_local_counts() -> None:
    for phrase in ["全市共计约 ", "占全市约 ", "of the citywide total of ", "NYC recorded "]:
        with pytest.raises(InvalidAction):
            local_count_scope(phrase)
    local_count_scope("全市排名第一的行政区有 ")
    local_count_scope("of all NYC boroughs, Queens recorded ")


def test_local_panel_requires_complete_comparable_groups() -> None:
    rows = [
        ("2025-10", "QUEENS", 6),
        ("2025-10", "MANHATTAN", 6),
        ("2025-11", "QUEENS", 6),
        ("2025-11", "MANHATTAN", 8),
    ]
    args = ({"QUEENS", "MANHATTAN"}, "2025-10-01", "2025-11-30", False)
    summary = monthly_leads(rows, *args)
    assert "1/2" in summary and "2025-11 · Manhattan 8" in summary
    assert "Queens / Manhattan 6" in summary
    assert not monthly_leads(rows[:-1], *args)
    assert not monthly_leads(rows + rows, *args)
    assert not monthly_leads(rows, args[0], args[1], "2025-12-31", False)


def test_comparison_across_groups_over_a_continuous_range() -> None:
    for msg in [
        "各区2025年4月至8月比较，每个月谁领先",
        "Compare monthly closures from April to August 2025 by district",
    ]:
        assert dates(msg) == (Dates(start="2025-04-01", end_inclusive="2025-08-31"), None)
    assert dates("Compare April vs August 2025 monthly totals")[1]
    action = Decision.from_wire(
        {"goals": ["housing"], "housing": [{"group_by": ["month", "district"]}]}
    )
    assert action.housing[0].group_by == ["district", "month"]
    with pytest.raises(ValidationError):
        Housing(group_by=["borough", "district"])
