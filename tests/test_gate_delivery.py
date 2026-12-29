"""Decision-level release regressions. Scripts are intentionally incomplete or inconsistent."""

import json
from collections.abc import Callable

import pytest

from backend.app.ai import completion, housing, temporal, transit_tools, weather
from backend.app.ai.datasets import Facts, Study, StudyResult
from backend.app.ai.decision_checks import bind_limits
from backend.app.ai.decisions import Ask, Reply, View
from backend.app.ai.housing import Housing, HousingResult, HousingRow
from backend.app.ai.meaning import objective
from backend.app.ai.transit_tools import Transit, TransitResult, TransitRow
from tests.test_analyst import agent
from tests.test_analyst import synthetic as synthetic
from tests.test_presentation import trace

SESSION = {"session_id": "reader", "conversation_id": "branches"}
SOURCE = dict(group_by=["month"], boroughs=["QUEENS"], categories=["Noise - Residential"])
FIRST = dict(goals=["geography", "time", "volume"], queries=[SOURCE])
CHART = dict(
    goals=["time"],
    answer="Peak: [E1.2.count].",
    sources=["E1"],
    views=[dict(source="E1", kind="line")],
)


@pytest.mark.anyio
@pytest.mark.parametrize(
    ("request_text", "kind"),
    [
        (
            "Back to the earlier Queens noise investigation: show those same monthly counts "
            "as a table, not a line chart.",
            "table",
        ),
        ("回到之前皇后区住宅噪音调查，不用重新查，只把相同的月度数据改为表格。", "table"),
        (
            "Go back to the earlier Queens noise results. Plot a line chart instead of a table.",
            "line",
        ),
    ],
)
async def test_topic_return_needs_visible_output_not_just_recall(
    synthetic: Callable, request_text: str, kind: str
) -> None:
    engine = agent(
        FIRST,
        CHART,
        dict(goals=["volume"], queries=[dict(boroughs=["MANHATTAN"])]),
        dict(goals=["volume"], answer="[E2.total] requests."),
        # Wrong/absent visual choices must not hide the requested result.
        dict(
            goals=["time"],
            purpose="revise",
            sources=["E1"],
            answer="Here are the results.",
            views=[dict(source="E1", kind="line" if kind == "table" else "table")],
            visuals=[],
        ),
    )
    a = await engine.run(
        Ask(message="Queens residential noise monthly line chart."), synthetic, **SESSION
    )
    b = await engine.run(
        Ask(parent=a.parent, message="New topic: Manhattan requests?"), synthetic, **SESSION
    )
    c = await engine.run(Ask(parent=b.parent, message=request_text), synthetic, **SESSION)
    assert c.status == "success" and c.execution.recalled == [a.execution.investigation]
    assert c.visuals == ["E1"] and c.views == [View(source="E1", kind=kind)]
    assert c.execution.evidence_reuse == ["E1"] and c.execution.tool_calls == 0
    assert c.evidence == [a.evidence[0].model_copy(update={"reused": True})]
    body = json.loads(engine.provider.seen[-1].payload("test"))
    exposed = json.loads(body["messages"][1]["content"])["evidence"]
    assert len(exposed) == 1 and exposed[0]["rows"] and exposed[0]["id"] == "E1"


@pytest.mark.anyio
async def test_restore_with_new_math_and_with_changed_scope(synthetic: Callable) -> None:
    engine = agent(
        FIRST,
        CHART,
        dict(
            goals=["volume"],
            answer="[C1] requests.",
            sources=["E1"],
            calculations=[dict(op="sum", args=["E1.1.count", "E1.2.count"])],
        ),
        dict(goals=["time"], queries=[dict(revise="E1", boroughs=["BRONX"])]),
        dict(goals=["time"], answer="Updated counts.", sources=["E2"]),
    )
    a = await engine.run(Ask(message="Queens residential noise by month."), synthetic, **SESSION)
    b = await engine.run(
        Ask(
            parent=a.parent, message="Same monthly counts as a table; also sum the first two rows."
        ),
        synthetic,
        **SESSION,
    )
    assert b.calculations[0].value == 10 and "10" in b.answer and b.visuals == ["E1"]
    assert [op["tool"] for op in b.execution.timeline] == ["calculate"]
    c = await engine.run(
        Ask(
            parent=a.parent, message="Switch to the Bronx instead and show the same monthly table."
        ),
        synthetic,
        **SESSION,
    )
    assert not c.execution.evidence_reuse and c.execution.tool_calls == 1
    assert c.evidence[0].query.boroughs == ["BRONX"] and c.visuals == ["E2"]
    payload = json.loads(engine.provider.seen[-1].payload("test"))
    assert json.loads(payload["messages"][1]["content"])["evidence"][0]["scope_only"]


@pytest.mark.anyio
async def test_unparsed_explicit_year_cannot_inherit_stale_dates(synthetic: Callable) -> None:
    engine = agent(
        {**FIRST, "queries": [{**SOURCE, "start": "2025-01-01", "end_inclusive": "2025-06-30"}]},
        CHART,
        dict(goals=["time"], queries=[dict(revise="E1")]),
        dict(
            goals=["time"],
            queries=[dict(revise="E1", start="2026-06-01", end_inclusive="2026-08-31")],
        ),
        dict(goals=["time"], sources=["E2"], answer="Updated monthly table."),
    )
    a = await engine.run(
        Ask(message="Show Queens residential noise by month."), synthetic, **SESSION
    )
    b = await engine.run(
        Ask(parent=a.parent, message="Same table but switch to summer 2026."), synthetic, **SESSION
    )
    assert b.execution.scope_blocks == 1 and b.execution.tool_calls == 1
    assert b.visuals == ["E2"] and not b.execution.evidence_reuse
    q = b.evidence[0].query
    assert (q.start, q.end_inclusive, q.boroughs) == ("2026-06-01", "2026-08-31", ["QUEENS"])


@pytest.mark.anyio
@pytest.mark.parametrize(
    ("subject", "edit", "bounds"),
    [
        (
            "Back to parking: put those figures in a table instead.",
            "Keep that table but change to the second half of 2025.",
            ("2025-07-01", "2025-12-31"),
        ),
        (
            "回到停车的分析，改成表格。",
            "保留之前的筛选，改成2026年上半年，出表格。",
            ("2026-01-01", "2026-06-30"),
        ),
    ],
)
async def test_partial_subject_return_then_edit_exposes_a_handle_not_observations(
    synthetic: Callable, subject: str, edit: str, bounds: tuple[str, str]
) -> None:
    stale_view = dict(
        goals=["time"],
        answer="The table follows.",
        sources=["E1"],
        views=[dict(source="E1", kind="table")],
    )
    engine = agent(
        dict(
            goals=["time"],
            queries=[
                dict(
                    group_by=["month"],
                    categories=["Illegal Parking"],
                    boroughs=["BROOKLYN"],
                    start="2025-01-01",
                    end_inclusive="2025-03-31",
                )
            ],
        ),
        CHART,
        dict(goals=["volume"], queries=[dict(boroughs=["QUEENS"])]),
        dict(goals=["volume"], answer="[E2.total] requests."),
        stale_view,
        stale_view,
        dict(goals=["time"], queries=[dict(revise="E1")]),
        dict(goals=["time"], answer="Updated.", sources=["E3"]),
    )
    a = await engine.run(
        Ask(message="Brooklyn Illegal Parking monthly line chart."), synthetic, **SESSION
    )
    b = await engine.run(
        Ask(parent=a.parent, message="New topic: Queens requests?"), synthetic, **SESSION
    )
    c = await engine.run(Ask(parent=b.parent, message=subject), synthetic, **SESSION)
    assert c.execution.recalled == [1] and c.execution.tool_calls == 0
    assert c.visuals == ["E1"] and c.views[0].kind == "table"
    d = await engine.run(Ask(parent=c.parent, message=edit), synthetic, **SESSION)
    assert d.visuals == ["E3"] and d.execution.tool_calls == 1 and not d.execution.evidence_reuse
    q = d.evidence[0].query
    assert (q.start, q.end_inclusive) == bounds
    assert (q.boroughs, q.categories, q.group_by) == (["BROOKLYN"], ["Illegal Parking"], ["month"])
    assert d.execution.rounds[0]["available"] == []
    brief = engine.provider.seen[-3]
    assert "time" in brief.still_needed
    prompt, state = json.loads(brief.payload("test"))["messages"]
    assert "No measured results yet" in prompt["content"]
    handle = json.loads(state["content"])["evidence"][0]
    assert handle["scope_only"] and "rows" not in handle
    assert any("revise" in v for v in engine.provider.seen[-2].feedback)


@pytest.mark.anyio
async def test_partial_subject_does_not_guess_between_investigations(synthetic: Callable) -> None:
    engine = agent(
        FIRST,
        CHART,
        dict(goals=["time"], queries=[{**SOURCE, "boroughs": ["BRONX"]}]),
        dict(goals=["time"], answer="Peak: [E2.2.count].", sources=["E2"]),
    )
    a = await engine.run(Ask(message="Queens residential noise by month."), synthetic, **SESSION)
    b = await engine.run(
        Ask(parent=a.parent, message="New topic: Bronx residential noise by month."),
        synthetic,
        **SESSION,
    )
    c = await engine.run(
        Ask(parent=b.parent, message="Go back to noise and show the table."), synthetic, **SESSION
    )
    assert c.status == "clarify" and not c.evidence and not c.execution.tool_calls


@pytest.mark.anyio
@pytest.mark.parametrize(
    "text",
    [
        "Show the last finding’s monthly complaint counts as a table.",
        "Show the previous monthly complaint counts in a table.",
    ],
)
async def test_generic_reference_does_not_match_an_older_category_name(
    synthetic: Callable, text: str
) -> None:
    engine = agent(
        dict(goals=["time"], queries=[{**SOURCE, "categories": ["Taxi Complaint"]}]),
        CHART,
        dict(goals=["time"], queries=[{**SOURCE, "categories": ["Illegal Parking"]}]),
        dict(goals=["time"], answer="Peak: [E2.2.count].", sources=["E2"]),
        dict(goals=["time"], answer="The monthly figures.", sources=["E2"]),
    )
    a = await engine.run(Ask(message="Queens Taxi Complaint by month."), synthetic, **SESSION)
    b = await engine.run(
        Ask(parent=a.parent, message="New topic: Queens Illegal Parking by month."),
        synthetic,
        **SESSION,
    )
    c = await engine.run(Ask(parent=b.parent, message=text), synthetic, **SESSION)
    assert c.execution.recalled == [2] and c.visuals == ["E2"]


@pytest.mark.parametrize(
    "boundary", ["after the first half of 2025", "before H2 2025", "2025年上半年之后"]
)
def test_qualified_half_year_is_not_an_exact_range(boundary: str) -> None:
    o = objective(f"Show monthly 311 counts {boundary}.")
    assert o.period is None and o.comparison is None


def test_named_performance_percentage_and_extra_minutes_are_not_interchangeable() -> None:
    q = Transit(operation="history", kind="reliability", mode="subway", route="B", metric="journey")
    assert (
        bind_limits(
            q, "Customer journey time performance and additional platform waiting time?", None
        ).metric
        == "cjtp"
    )
    assert bind_limits(q, "CJTP and additional journey minutes", None) == q
    assert (
        bind_limits(q, "CJTP and additional total journey time (wait + travel) in minutes", None)
        == q
    )
    assert bind_limits(q, "Compare average journey time, not CJTP.", None) == q
    assert bind_limits(q, "额外旅程时间与旅程时间达标率", None) == q
    assert bind_limits(q, "乘客行程准时率是多少？", None).metric == "cjtp"
    assert (
        bind_limits(q.model_copy(update={"metric": "wait"}), "CJTP and waiting time", None).metric
        == "wait"
    )


@pytest.mark.anyio
async def test_view_without_prose_still_depends_on_current_edition(synthetic: Callable) -> None:
    engine = agent(
        FIRST,
        {**CHART, "answer": "Measured."},
        FIRST,
        dict(goals=["time"], sources=["E2"], answer="Updated."),
    )
    a = await engine.run(Ask(message="Queens residential noise by month."), synthetic, **SESSION)
    assert not a.references
    engine.memory.entries[a.parent].archive[0].evidence[0].edition = "retired"
    b = await engine.run(
        Ask(parent=a.parent, message="Show those same values as a table."), synthetic, **SESSION
    )
    assert b.execution.invalidated == ["E1"] and b.execution.relation == "recheck"
    assert b.visuals == ["E2"] and not b.execution.evidence_reuse


@pytest.mark.anyio
async def test_repeated_bad_proposals_do_not_destroy_a_verified_view(synthetic: Callable) -> None:
    engine = agent(FIRST, CHART, {}, {})
    a = await engine.run(Ask(message="Queens residential noise by month."), synthetic, **SESSION)
    b = await engine.run(
        Ask(parent=a.parent, message="Show those same values as a table."), synthetic, **SESSION
    )
    assert b.status == "partial" and b.execution.fallback
    assert b.visuals == ["E1"] and b.views[0].kind == "table" and not b.execution.tool_calls


def hpd(q: Housing, eid: str, totals: dict | None = None) -> HousingResult:
    return HousingResult(
        id=eid,
        edition_sha256="test",
        observed_at="2025-11-01",
        query=q,
        rows=[
            HousingRow(
                label="Queens",
                borough="QUEENS",
                district=None,
                group=None,
                metrics={"violations": 3, **({"requests": 0} if q.compare_311 else {})},
            )
        ],
    )


def noaa(q: Study, eid: str, *_: object) -> StudyResult:
    return StudyResult(
        id=eid,
        query=q,
        stations=[],
        rows=[Facts(label="station", metrics={"daily_mean": 11.0, "n": 30})],
    )


@pytest.mark.anyio
async def test_generic_volume_does_not_cover_a_separate_measurement(
    synthetic: Callable, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(weather, "analyze", noaa)
    monkeypatch.setattr(housing, "analyze", hpd)
    first = dict(
        goals=["volume", "weather", "housing"], studies=[dict(operation="summary")], housing=[{}]
    )
    premature = dict(goals=["volume"], answer="There were more complaints.", sources=["W1", "H1"])
    text = "In Queens in January 2025 report temperature, 311 requests and HPD violations."
    engine = agent(
        first,
        premature,
        dict(goals=["volume"], queries=[{}]),
        dict(
            goals=["volume"],
            sources=["W1", "H1", "E1"],
            answer="311: [E1.total] requests. HPD: [H1.1.violations] violations. "
            "Temperature: [W1.1.daily_mean] °C.",
        ),
    )
    reply = await engine.run(Ask(message=text), synthetic)
    assert engine.provider.seen[1].still_needed == ["volume"]
    assert "311" in engine.provider.seen[2].open_measures[0]
    assert reply.execution.delivered_by["volume"] == ["E1"]
    assert not reply.execution.unanswered and reply.execution.tool_calls == 3
    assert "more complaints" not in reply.answer and reply.references == ["E1.total"]
    stalled = agent(first, premature, premature)
    partial = await stalled.run(Ask(message=text), synthetic)
    assert partial.status == "partial" and partial.housing and partial.studies
    assert "volume" in partial.execution.unanswered and "311" in partial.answer
    assert "more complaints" not in partial.answer


def test_daily_summary_requires_a_value_not_a_sample_size() -> None:
    o = objective("Give temperature and 311 counts in May 2025.")
    study = noaa(Study(operation="summary", **o.period.model_dump()), "W1")
    result = Reply(status="success", answer="", studies=[study], execution=trace("weather"))
    study.rows[0].metrics = {"daily_n": 1, "daily_mean": 0.0, "n": 0}
    assert completion.check({"weather"}, o, result).ids == {"weather": ["W1"]}
    study.rows[0].metrics = {"n": 1}
    assert "weather" in completion.check({"weather"}, o, result).gaps


def test_joint_witnesses_are_per_measure_and_period_and_zero_is_a_value() -> None:
    text = "Compare 311 complaints and HPD violations in March and May 2025."
    o = objective(text)
    requested = completion.named_goals(text, o)
    assert requested == {"volume", "housing"}
    one, two = o.comparison.before, o.comparison.after
    first = hpd(Housing(**one.model_dump(), compare_311=["Noise - Residential"]), "H1")
    second = hpd(Housing(**two.model_dump()), "H2")
    result = Reply(status="success", answer="", housing=[first, second], execution=trace("housing"))
    proof = completion.check(requested, o, result)
    assert proof.gaps == {"volume": "2025-05-01 – 2025-05-31"}
    assert proof.ids["housing"] == ["H1", "H2"]
    second.query.compare_311 = first.query.compare_311
    second.rows[0].metrics["requests"] = 4
    proof = completion.check(requested, o, result)
    proof.disclose(result, False)
    assert "311: 0" in result.answer and "311: 4" in result.answer
    assert (
        "H1.1.requests" in result.study_references and "H2.1.violations" in result.study_references
    )
    o.categories = ["Illegal Parking"]
    assert "volume" in completion.check(requested, o, result).gaps
    assert not completion.named_goals("HPD violations in May 2025, without 311.", o)
    assert not completion.named_goals("2025年3月311 违规停车有多少条？", o)
    assert not completion.named_goals("311 train noise complaints in May 2025", o)
    assert not completion.named_goals("Explain HPD versus 311 without querying the database.", o)


@pytest.mark.parametrize(
    ("text", "start", "end"),
    [
        (
            "Total ridership change July–September 2026 versus the same months in 2025",
            "2026-07-01",
            "2026-09-30",
        ),
        ("2026年2至4月客流总量同比变化百分比", "2026-02-01", "2026-04-30"),
        ("Compare Q4 2025 vs Q4 2026 totals", "2026-10-01", "2026-12-31"),
        ("February 2024 year-over-year total growth", "2024-02-01", "2024-02-29"),
    ],
)
def test_official_paired_projection_keeps_exact_whole_months(
    text: str, start: str, end: str
) -> None:
    q = Transit(operation="history", mode="bus", kind="monthly", months=12)
    matched = bind_limits(q, text, None)
    assert matched == Transit(operation="history", mode="bus", kind="yoy", start=start, end=end)
    station = Transit(operation="history", kind="station")
    assert bind_limits(station, text, None) == station
    assert bind_limits(q, "July to September 2026 monthly totals", None) == q
    assert bind_limits(q, "Show the change in ridership from 2025-07 to 2026-09", None) == q


@pytest.mark.anyio
async def test_monthly_selection_cannot_finish_with_just_a_direction(
    synthetic: Callable, monkeypatch: pytest.MonkeyPatch
) -> None:
    def reports(q: Transit, eid: str, _: dict) -> TransitResult:
        assert q.kind == "yoy" and q.start == "2026-07-01" and q.end == "2026-09-30"
        return TransitResult(
            id=eid,
            query=q,
            date="2026-07 – 2026-09",
            edition="test",
            note="",
            rows=[
                TransitRow(
                    label="Q3",
                    metrics={"prior": 800, "rides": 780, "months": 3, "change_pct": -2.5},
                )
            ],
        )

    monkeypatch.setattr(transit_tools, "analyze", reports)
    service = agent(
        dict(goals=["transit", "comparison"], transit=[dict(operation="history", kind="monthly")]),
        dict(goals=["transit"], answer="Ridership declined.", sources=["T1"]),
    )
    m = (
        "Using official monthly subway reports, show total ridership and percent change "
        "July–September 2026 vs those months in 2025."
    )
    result = await service.run(Ask(message=m), synthetic)
    assert "800 → 780 (-2.50%)" in result.answer and "T1.1.prior" in result.study_references
    result.transit[0].rows[0].metrics["months"] = 2
    assert "comparison" in completion.check(set(), objective(m), result).gaps


@pytest.mark.anyio
async def test_incomplete_period_does_not_absorb_last_whole_month(
    synthetic: Callable, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(temporal, "research", lambda: True)
    windows = {
        "311": {"first": "2025-01-01", "last": "2025-09-08", "complete_through": "2025-09-07"}
    }
    monkeypatch.setattr(temporal, "source_windows", lambda: windows)
    engine = agent(
        dict(
            goals=["volume", "coverage"],
            queries=[
                {"start": "2025-09-01", "end_inclusive": "2025-09-30"},
                {"start": "2025-08-01", "end_inclusive": "2025-08-31"},
            ],
        ),
        dict(goals=["volume"], answer="August: [E2.total] requests."),
    )
    result = await engine.run(
        Ask(
            message=("Is September 2025 complete for 311? Give the total for the last full month.")
        ),
        synthetic,
    )
    assert result.execution.tool_calls == 2
    assert result.evidence[0].query.start == "2025-08-01"
    assert result.execution.delivered_by["volume"] == ["E2"]
