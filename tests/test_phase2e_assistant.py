"""No DB or model. Simulate distinct accepted clocks; never replace historical answers."""

import json
from datetime import date
from functools import cache

import pytest

from backend.app.ai import decomposition, meaning, semantic, temporal
from backend.app.ai.analyst import calendar_notice
from backend.app.ai.contracts import Dates
from backend.app.ai.decisions import Brief, Context, Reply, Trace
from backend.app.ai.grounding import bind
from backend.app.ai.meaning import aligned_pair, constrain, dates, objective
from backend.app.ai.semantic import Query, Row, Table
from backend.app.services import research_status


@pytest.fixture(autouse=True)
def clocks(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("CITYQUERY_RESEARCH", "1")
    monkeypatch.setattr(temporal, "today", lambda: date(2026, 12, 22))
    monkeypatch.setitem(temporal.METADATA, "complete", ["2025-01-01", "2026-11-30"])
    monkeypatch.setattr(meaning, "DEFAULT", Dates(start="2025-01-01", end_inclusive="2026-11-30"))
    categories = sorted(set(semantic.CATEGORIES) | {"Heat/Hot Water"})
    monkeypatch.setattr(semantic, "CATEGORIES", categories)
    monkeypatch.setattr(meaning, "CATEGORIES", categories)
    monkeypatch.setattr(decomposition, "CATEGORIES", categories)
    source = dict(first="2025-01-01", last="2026-12-22", complete_through="2026-12-21")
    values = [
        dict(source, id="311"),
        dict(
            source,
            id="hpd",
            first="2025-01-02",
            scoped_from="2025-01-01",
            complete_through="2026-10-31",
        ),
        dict(source, id="weather", complete_through="2026-11-30"),
        dict(
            source,
            id="zori",
            notes=["restricted payload"],
            count=876543,
            edition="private fingerprint",
        ),
        dict(source, id="arbitrary dataset"),
    ]
    monkeypatch.setattr(research_status, "datasets", lambda: values)
    monkeypatch.setattr(temporal, "source_windows", cache(temporal.source_windows.__wrapped__))


@pytest.mark.parametrize(
    "question",
    [
        "2026年和2025年相比，纽约的主要城市问题发生了什么变化？",
        "今年布朗克斯的供暖投诉比去年更多吗？",
        "今年哪个地区的城市问题改善最明显？",
        "Compare year-to-date 311 to the same period last year",
        "2026年1至11月和2025年1至11月的请求相比",
        "This year versus last year",
        "Compare January to November 2025 vs January to November 2026",
    ],
)
def test_annual_comparison_uses_full_matching_months(question: str) -> None:
    period, comparison = dates(question)
    assert not period and comparison
    assert comparison.before == Dates(start="2025-01-01", end_inclusive="2025-11-30")
    assert comparison.after == Dates(start="2026-01-01", end_inclusive="2026-11-30")


def test_concept_comparison_merges_case_but_not_other_heat_categories() -> None:
    o = objective("今年布朗克斯的供暖投诉比去年更多吗？")
    proposal = aligned_pair({"group_by": ["borough"]}, o, ["comparison"])
    verified, _ = constrain(Query.model_validate(proposal), o)
    assert verified.boroughs == ["BRONX"] and verified.baseline == o.comparison.before
    assert set(verified.categories) == {"HEAT/HOT WATER", "Heat/Hot Water"}
    assert meaning.issue_labels(["HEAT/HOT WATER"], "exact label") == ["HEAT/HOT WATER"]


def test_case_only_recoding_cannot_create_a_driver() -> None:
    q = Query(
        start="2026-01-01",
        end_inclusive="2026-11-30",
        baseline=Dates(start="2025-01-01", end_inclusive="2025-11-30"),
        group_by=["category"],
    )
    t = Table(id="E1", query=q)
    old = [Row(labels=["HEAT/HOT WATER"], count=12), Row(labels=["Non-Residential Heat"], count=1)]
    new = [Row(labels=["HEAT/HOT WATER"], count=2), Row(labels=["Heat/Hot Water"], count=11)]
    decomposition.decompose(t, old, new)
    assert t.before_total == t.total == 13
    assert {r.labels[0]: r.delta for r in t.rows} == {
        "HEAT/HOT WATER": 1,
        "Non-Residential Heat": -1,
    }
    assert (
        decomposition.recoded(q.model_copy(update={"categories": ["Heat/Hot Water"]}), new) == new
    )


def test_no_implicit_month_year_or_budget_coercion() -> None:
    for text in ("What happened in September?", "What about October?", "去年冬季", "月租预算$2026"):
        assert dates(text) == (None, None)
    assert dates("2025年11月到2026年2月")[0] == Dates(
        start="2025-11-01", end_inclusive="2026-02-28"
    )
    assert dates("2025年")[0] == Dates(start="2025-01-01", end_inclusive="2025-12-31")
    assert dates("2026年全年")[0].end_inclusive == "2026-12-31"
    assert dates("2026 Q1 vs 2025 Q1")[1].before.start == "2025-01-01"
    assert dates("今年1月同比")[1].after.end_inclusive == "2026-01-31"


def test_independent_source_dates_and_metadata_disclosure() -> None:
    assert dates("今年 311 与 HPD 违规同比")[1].after.end_inclusive == "2026-10-31"
    assert dates("今年天气同比")[1].after.end_inclusive == "2026-11-30"
    hpd = temporal.evidence_windows()["hpd"]
    assert hpd.start == "2025-01-01"  # first scoped day had no notices
    assert temporal.event_span(hpd, "311", "hpd")["end_inclusive"] == "2026-11-30"
    brief = Brief(
        question="2026 vs 2025", context=Context(), evidence=[], objectives=["comparison"]
    )
    body = brief.payload("test").decode()
    for restricted in ("restricted payload", "876543", "private fingerprint", "arbitrary dataset"):
        assert restricted not in body
    clock = json.loads(json.loads(body)["messages"][1]["content"])["calendar"]
    assert clock["NYC_today"] == "2026-12-22"
    assert clock["observations"]["311"]["last"] == "2026-12-22"


def test_incomplete_comparison_can_keep_exact_observed_side_only() -> None:
    o = objective("2026年12月纽约已经有多少311请求？覆盖到几号，整月可以和去年12月比较吗？")
    assert o.comparison
    proposed = Query(start="2026-12-01", end_inclusive="2026-12-22")
    selected, _ = constrain(proposed, o)
    assert selected.end_inclusive == "2026-12-31"
    scalar = {**proposed.model_dump(), "baseline": o.comparison.before.model_dump()}
    assert Query.model_validate(aligned_pair(scalar, o, ["comparison"])) == selected
    t = Table(id="E1", query=selected, coverage="partial", total=42, rows=[Row(count=42)])
    assert meaning.supported_side(o, [t]) == [t]
    wrong = o.model_copy(update={"boroughs": ["QUEENS"]})
    assert not meaning.supported_side(wrong, [t])
    r = Reply(
        status="partial", answer="已观测 42 条。", evidence=[t], execution=Trace.model_construct()
    )
    calendar_notice(r, o, True)
    assert "不能作整期同比" in r.answer and "2026-12-22" in r.answer
    days = Dates(start="2026-12-01", end_inclusive="2026-12-15")
    assert temporal.event_span(days, "weather", "311") == days.model_dump()


def test_two_separate_comparable_reads_are_time_evidence_not_a_series() -> None:
    from backend.app.ai.objectives import capacity

    tables = [
        Table(
            id=f"E{i}",
            query=Query(start=f"{y}-01-01", end_inclusive=f"{y}-11-30"),
            total=42,
            rows=[Row(count=42)],
        )
        for i, y in enumerate((2025, 2026), 1)
    ]
    trace = Trace.model_construct(objectives=["comparison", "time"], timeline=[])
    assert "time" in capacity(tables, trace)
    trace.obligations = ["time"]
    assert "time" not in capacity(tables, trace)


def test_provisional_data_cannot_become_a_complete_year() -> None:
    t = Table(
        id="E1",
        query=Query(start="2026-01-01", end_inclusive="2026-12-31"),
        coverage="partial",
        total=5,
        rows=[Row(count=5)],
    )
    assert not bind("2026年全年有[E1.total]条请求。", [t]).text
    assert not bind("2025年有[E1.total]条请求。", [t]).text
    r = Reply(
        status="partial", answer="Observed only.", evidence=[t], execution=Trace.model_construct()
    )
    calendar_notice(r, objective("2026年全年"), False)
    assert "2026-12-22" in r.answer and "provisional" in r.answer
    t.coverage = "complete"
    t.query = Query(start="2025-01-01", end_inclusive="2025-12-31")
    assert "全年" in bind("2025年全年有[E1.total]条请求。", [t]).text
