"""Explicit presentation choices must survive validation without inventing chart points."""

from collections.abc import Callable

import pytest

from backend.app.ai.decisions import Ask, Decision, View
from backend.app.ai.grounding import views
from backend.app.ai.presentation import display_request
from backend.app.ai.semantic import Dimension, Query, Row, Table
from tests.test_analyst import agent
from tests.test_analyst import synthetic as synthetic


@pytest.mark.anyio
async def test_monthly_bar_then_line_without_table(synthetic: Callable) -> None:
    query = dict(group_by=["month"], start="2025-01-01", end_inclusive="2025-02-28")
    result = dict(goals=["time"], sources=["E1"], answer="Peak: [E1.2.count].")
    engine = agent(
        dict(goals=["time"], queries=[query]),
        dict(**result, views=[dict(source="E1", kind="line")]),
        dict(**result, views=[dict(source="E1", kind="table")]),
    )
    session = dict(session_id="reader", conversation_id="views")
    first = await engine.run(
        Ask(message="Show monthly request counts as a bar chart."), synthetic, **session
    )
    assert first.views == [View(source="E1", kind="bar")] and first.visuals == ["E1"]
    second = await engine.run(
        Ask(parent=first.parent, message="把相同的月度数字改成折线图，不用表了。"),
        synthetic,
        **session,
    )
    assert second.views == [View(source="E1", kind="line")] and second.visuals == ["E1"]
    assert not second.execution.tool_calls and second.evidence[0].rows == first.evidence[0].rows


@pytest.mark.parametrize(
    ("message", "kind"),
    [
        ("折线图，不用表格。", "line"),
        ("画柱状图，别用表。", "bar"),
        ("改用表，不要折线图。", "table"),
        ("不用重新查，改用表格。", "table"),
        ("不用表了。", None),
        ("Use a line chart; don't show a table.", "line"),
        ("A table rather than a bar graph.", "table"),
        ("No tables, use a bar plot.", "bar"),
        ("Do not use a line chart.", None),
        ("Text only, no tables.", "text"),
        ("A line graph, not text only.", "line"),
    ],
)
def test_display_request_skips_negated_formats(message: str, kind: str | None) -> None:
    assert display_request(message) == kind


@pytest.mark.parametrize(
    ("grain", "first", "second", "valid"),
    [
        ("day", "2025-02-28", "2025-03-01", True),
        ("week", "2025-01-06", "2025-01-13", True),
        ("month", "2025-01-01", "2025-02-01", True),
        ("quarter", "2025-01-01", "2025-04-01", True),
        ("month", "2025-01-01", "2025-03-01", False),
        ("month", "2025-02-01", "2025-01-01", False),
        ("month", "2025-01-01", "2025-01-01", False),
        ("month", "2025-01-02", "2025-02-01", False),
        ("week", "2025-01-07", "2025-01-14", False),
        ("quarter", "2025-02-01", "2025-05-01", False),
        ("day", "2025-02-29", "2025-03-01", False),
        ("day", "2025-06-30", "2025-07-01", False),
    ],
)
def test_chart_bucket_alignment(grain: Dimension, first: str, second: str, valid: bool) -> None:
    table = Table(
        id="E1",
        query=Query(group_by=[grain], start="2025-01-01", end_inclusive="2025-06-30"),
        rows=[Row(labels=[first], count=1), Row(labels=[second], count=2, delta=1)],
    )
    charts = [View(source="E1", kind="bar"), View(source="E1", kind="line")]
    decision = Decision(goals=["time"], answer="Trend", views=charts)
    assert views(decision, [table]) == (charts if valid else [])
    if valid:
        table.coverage = "partial"
        assert not views(decision, [table])
        table.coverage = "complete"
        assert not views(decision, [table.model_copy(update={"truncated": True})])
        table.rows[1].delta = None
        assert not views(decision, [table])


def test_categorical_bars_do_not_enable_lines() -> None:
    table = Table(
        id="E1",
        query=Query(group_by=["borough"]),
        rows=[Row(labels=["BRONX"], count=1), Row(labels=["QUEENS"], count=2, delta=1)],
    )
    bar = View(source="E1", kind="bar")
    decision = Decision(
        goals=["geography"], answer="Compare", views=[bar, View(source="E1", kind="line")]
    )
    assert views(decision, [table]) == [bar]
