"""Scope, projection, rendering and evidence reuse are separate decisions."""

import json
from collections.abc import Callable

import pytest

from backend.app.ai import semantic
from backend.app.ai.decisions import Ask, Brief, Context, View
from backend.app.ai.meaning import objective
from backend.app.ai.semantic import Query, Row, Table, summarize
from tests.test_analyst import agent, fixture
from tests.test_analyst import synthetic as synthetic

SESSION = dict(session_id="local", conversation_id="decision")
READ = dict(
    goals=["time"],
    queries=[
        dict(
            categories=["Rodent"],
            boroughs=["QUEENS"],
            start="2025-01-01",
            end_inclusive="2025-02-28",
            group_by=["month"],
        )
    ],
)


def proposed(eid: str, metric: str = "count") -> dict:
    return dict(
        goals=["time"],
        sources=[eid],
        answer="See the series.",
        views=[dict(kind="table", source=eid, metric=metric)],
        visuals=[],
    )


@pytest.mark.parametrize(
    ("message", "metric"),
    [
        ("Show % Closed.", "closed_percent"),
        ("What % of requests are closed?", "closed_percent"),
        ("按创建月份画出当前已关闭的比例。", "closed_percent"),
        ("Show the percentage of cases currently marked Closed.", "closed_percent"),
        ("Use requests per calendar day instead of counts.", "daily"),
        ("Only show monthly counts, not the daily average.", "count"),
        ("Don't show the closure rate, only monthly counts now.", "count"),
        ("不要日均，改为每月总数。", "count"),
    ],
)
def test_requested_projection(message: str, metric: str) -> None:
    assert objective(message).metric == metric


def test_daily_denominator_does_not_depend_on_display_order() -> None:
    for dims in (["month", "borough"], ["borough", "month"], ["borough"], []):
        q = Query(start="2025-01-28", end_inclusive="2025-02-03", group_by=dims)
        t = Table(id="E1", query=q)
        row = Row(labels=["2025-01-01" if g == "month" else "QUEENS" for g in dims], count=14)
        summarize(t, [row])
        assert row.daily == (3.5 if "month" in dims else 2)
        t = Table(id="E2", query=q, coverage="partial")
        summarize(t, [Row(labels=row.labels, count=14)])
        assert t.rows[0].daily is None


@pytest.mark.anyio
async def test_project_reuse_restore_and_materialize(
    synthetic: Callable, monkeypatch: pytest.MonkeyPatch
) -> None:
    def observe(c: object, q: Query, eid: str) -> Table:
        t = fixture(q, eid)
        if q.closure:
            for r in t.rows:
                r.closed = r.count // 2
                r.closed_percent = 50
        return t

    monkeypatch.setattr(semantic, "aggregate", observe)
    service = agent(
        READ,
        proposed("E1"),
        proposed("E1"),
        proposed("E1", "share"),
        dict(goals=["volume"], queries=[dict(boroughs=["BRONX"])]),
        dict(goals=["volume"], answer="[E2.total] cases."),
        proposed("E1"),
        proposed("E1"),
        proposed("E3"),
        proposed("E3"),
    )

    async def ask(s: str, parent: str | None = None):
        return await service.run(Ask(message=s, parent=parent), synthetic, **SESSION)

    a = await ask("Queens Rodent monthly table.")
    b = await ask("Keep the months but use requests per calendar day in a table.", a.parent)
    c = await ask("Make a bar chart.", b.parent)
    assert b.views == [View(kind="table", source="E1", metric="daily")]
    assert c.views == [View(kind="bar", source="E1", metric="daily")]
    assert b.execution.tool_calls == c.execution.tool_calls == 0
    d = await ask("New topic: Bronx counts.", c.parent)
    e = await ask("Back to Rodent, show the same series as a table.", d.parent)
    assert e.views == b.views and e.execution.tool_calls == 0
    f = await ask("Now replace that with % Closed in a table.", e.parent)
    assert f.views == [View(kind="table", source="E3", metric="closed_percent")]
    assert f.evidence[0].query.closure and f.execution.tool_calls == 1
    assert f.evidence[0].query.categories == ["Rodent"]
    assert not f.execution.evidence_reuse and "closure" in f.execution.completed
    g = await ask("用柱状图显示。", f.parent)
    assert g.views == [View(kind="bar", source="E3", metric="closed_percent")]
    assert g.execution.tool_calls == 0


@pytest.mark.anyio
async def test_return_with_location_change_without_view_keyword(synthetic: Callable) -> None:
    service = agent(
        READ, proposed("E1"), dict(goals=["time"], queries=[dict(revise="E1")]), proposed("E2")
    )
    a = await service.run(Ask(message="Queens Rodent monthly table."), synthetic, **SESSION)
    b = await service.run(
        Ask(parent=a.parent, message="Back to Rodent, this time in Brooklyn."), synthetic, **SESSION
    )
    assert b.execution.relation == "modify" and b.evidence[0].query.boroughs == ["BROOKLYN"]
    assert b.execution.tool_calls == 1 and not b.execution.evidence_reuse


def test_result_context_preserves_cells_and_reopens_catalogue_on_feedback() -> None:
    brief = Brief(
        context=Context(),
        question="What changed?",
        objectives=["volume"],
        evidence=[fixture(Query())],
    )
    compact = brief.payload("test")
    wire = json.loads(json.loads(compact)["messages"][1]["content"])
    assert wire["evidence"][0]["rows"] and wire["evidence"][0]["total"] == 10
    brief.feedback = ["queries: invalid selector"]
    assert len(compact) < len(brief.payload("test")) / 2


def test_series_extremes_check_the_named_measure_and_keep_other_findings() -> None:
    from backend.app.ai.grounding import bind

    q = Query(start="2025-02-01", end_inclusive="2025-05-31", group_by=["month"])
    t = Table(id="E1", query=q)
    summarize(
        t,
        [Row(labels=[f"2025-{m:02d}-01"], count=n) for m, n in enumerate((310, 320, 200, 290), 2)],
    )
    assert not bind(
        "The largest month-over-month increase was in May, up [E1.4.delta].", [t]
    ).rejected
    assert bind(
        "The largest month-over-month increase was in March, up [E1.2.delta].", [t]
    ).rejected
    assert bind("The largest monthly increase was in May, up [E1.2.delta].", [t]).rejected
    assert not bind("4 月降幅最大，为 [E1.3.delta] 件。", [t]).rejected
    assert bind("The highest daily rate was [E1.2.daily].", [t]).rejected
    assert not bind("The highest daily rate was [E1.1.daily].", [t]).rejected
    result = bind("March had [E1.2.count] requests; the largest increase was [E1.2.delta].", [t])
    assert result.text == "March had 320 requests." and result.rejected == 1
