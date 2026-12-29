"""Observable outcomes at the product entry point with scripted model decisions."""

import json
from collections.abc import Callable

import pytest
from fastapi import HTTPException

from backend.app.ai import temporal, weather
from backend.app.ai.datasets import Facts, Study, StudyResult
from backend.app.ai.decisions import Ask
from backend.app.ai.meaning import objective
from backend.app.ai.metrics import resolve
from backend.app.ai.presentation import sentences
from backend.app.ai.semantic import InvalidAction, Query, Row, Table, summarize
from tests.test_analyst import agent
from tests.test_analyst import synthetic as synthetic

pytestmark = pytest.mark.anyio


def weather_panel(q: Study, wid: str, counts: object, place: tuple | None) -> StudyResult:
    if q.method == "grid":
        raise InvalidAction("Grid needs boroughs and TAVG or PRCP.")
    return StudyResult(
        id=wid,
        query=q,
        stations=[],
        rows=[Facts(label="sample", metrics={"daily_mean": 1.8, "n": 31})],
    )


async def test_verified_next_step_after_mixed_failure_and_premature_answer(
    synthetic: Callable, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(weather, "analyze", weather_panel)
    q = {"operation": "summary", "variable": "SNOW"}
    service = agent(
        dict(goals=["weather", "volume"], studies=[dict(**q, method="grid")], queries=[{}]),
        dict(
            goals=["volume"],
            answer="Total [E1.total]. I'll look into weather.",
            missing=["weather"],
        ),
        dict(goals=["weather"], studies=[q]),
        dict(
            goals=["volume", "weather"],
            answer="Total [E1.total]. Mean snow [W1.1.daily_mean] mm.",
            sources=["W1", "E1"],
        ),
        dict(
            goals=["discussion"],
            answer="The mean was [W1.1.daily_mean] mm.",
            sources=["W1"],
            visuals=["W1"],
        ),
    )
    ids = dict(session_id="s", conversation_id="c")
    r = await service.run(Ask(message="How many requests and how much snowfall?"), synthetic, **ids)
    x = r.execution
    assert r.status == "success" and "1.8" in r.answer and "I'll" not in r.answer
    assert not x.unresolved_measures and len(x.operations) == 1 and x.tool_calls == 3
    assert service.provider.seen[2].outstanding == ["SNOW"]
    assert service.provider.seen[2].failures[0]["kind"] == "incompatible_parameters"
    assert any(e["event"] == "replanned" for e in x.events)
    assert "I'll" not in json.dumps(x.events)
    summary = await service.run(
        Ask(parent=r.parent, message="Give a short summary."), synthetic, **ids
    )
    assert summary.execution.tool_calls == 0 and "1.8" in summary.answer
    assert "W1" in summary.execution.evidence_reuse and summary.visuals == []


async def test_bad_schema_then_alternate_method_gets_new_feedback(
    synthetic: Callable, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(weather, "analyze", weather_panel)
    service = agent(
        dict(goals=["weather"], studies=[{"operation": "summary", "variable": "private_invalid"}]),
        dict(goals=["weather"], studies=[{"operation": "summary", "method": "grid"}]),
        dict(goals=["weather"], studies=[{"operation": "summary", "method": "auto"}]),
        dict(goals=["weather"], answer="Mean [W1.1.daily_mean] °C.", sources=["W1"]),
    )
    r = await service.run(Ask(message="What was the temperature?"), synthetic)
    assert r.status == "success" and r.execution.model_calls == 4
    repair = service.provider.seen[1]
    assert (
        "TAVG" in str(repair.feedback) and "private_invalid" not in repair.payload("test").decode()
    )
    assert r.execution.events[-1]["event"] == "terminated"


async def test_repeat_failed_action_does_not_execute_again(
    synthetic: Callable, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(weather, "analyze", weather_panel)
    bad = dict(goals=["weather"], studies=[{"operation": "summary", "method": "grid"}])
    r = await agent(bad, bad).run(Ask(message="Weather?"), synthetic)
    assert r.execution.failure == "no_progress" and r.execution.tool_calls == 1
    assert r.execution.unresolved_measures == ["TAVG"]


async def test_no_execution_credit_for_promised_derived_work(synthetic: Callable) -> None:
    service = agent(
        dict(goals=["discussion"], measures=["calculation"], answer="I will calculate it."),
        dict(
            goals=["discussion"],
            calculations=[{"op": "multiply", "args": [3, 7]}],
            answer="Total [C1].",
        ),
    )
    result = await service.run(Ask(message="What is three times seven?"), synthetic)
    assert "21" in result.answer and result.execution.tool_calls == 1
    assert not result.execution.unresolved_measures


async def test_new_scope_with_same_total_is_progress(synthetic: Callable) -> None:
    service = agent(
        *[
            dict(goals=["volume"], queries=[dict(boroughs=[b])])
            for b in ["BRONX", "QUEENS", "BROOKLYN", "MANHATTAN"]
        ],
        dict(goals=["volume"], answer="Total [E4.total]."),
    )
    result = await service.run(Ask(message="Compare observations"), synthetic)
    assert result.execution.tool_calls == 4 and result.execution.termination != "no_progress"


async def test_no_unbound_choice(synthetic: Callable) -> None:
    service = agent()
    with pytest.raises(HTTPException) as e:
        await service.run(Ask(message="First", choice="P1"), synthetic)
    assert e.value.status_code == 409 and not service.provider.seen


def test_parenthetical_and_catalogue_labels() -> None:
    assert len(sentences("Try the second (slower; fewer transfers).")) == 1
    assert temporal.event_sources("Snow or Ice 311 requests") == {"311"}
    assert temporal.event_sources("Snow or Ice 311 requests vs weather") == {"311", "weather"}


def test_weekday_uses_calendar_exposure_and_complete_scope() -> None:
    q = Query(start="2025-07-01", end_inclusive="2025-07-31", group_by=["weekday"])
    t = Table(id="E1", query=q)
    # Zero-count days must still contribute exposure. July has five Tuesdays.
    summarize(t, [Row(labels=["Tuesday"], count=23), Row(labels=["Saturday"], count=24)])
    assert t.rows[0].days == 5 and t.rows[0].daily == 4.6
    assert (t.weekday_daily, t.weekend_daily) == (1.0, 3.0)
    assert t.public()["[E1.weekday_daily]"]["days"] == 23
    m = resolve([t], "E1.weekend_daily")
    assert m.numerator == 24 and m.denominator == 8 and m.scope.facet("weekday") == ("weekend",)
    assert m.inputs == ("E1.2.count",)
    assert objective("比较周末和工作日，按每天的量比较").metric == "daily"
    assert objective("逐日趋势").grain == "day"
    t.truncated = True
    with pytest.raises(InvalidAction):
        resolve([t], "E1.weekday_daily")
    t = Table(id="E2", query=q, coverage="partial")
    summarize(t, [Row(labels=["Saturday"], count=3)])
    assert t.rows[0].daily is None and t.weekend_daily is None


async def test_hypothetical_calculation_with_unrecognized_goal(synthetic: Callable) -> None:
    r = await agent(
        dict(
            goals=["calculation"],
            calculations=[dict(op="multiply", args=[6, 7])],
            answer="Total [C1].",
        )
    ).run(Ask(message="What is six times seven?"), synthetic)
    assert r.execution.tool_calls == 1 and "42" in r.answer


async def test_spurious_final_label_does_not_create_a_new_task(synthetic: Callable) -> None:
    r = await agent(
        dict(goals=["volume"], queries=[{}]),
        dict(goals=["volume"], measures=["housing_rate"], answer="Total [E1.total]."),
    ).run(Ask(message="How many 311 reports?"), synthetic)
    assert r.status == "success" and not r.execution.unresolved_measures and "10" in r.answer


async def test_invalid_math_with_surviving_sentence_replans(synthetic: Callable) -> None:
    service = agent(
        dict(
            goals=["discussion"],
            calculations=[dict(op="divide", args=[10, 0])],
            answer="Answer [C1]. Excludes food.",
        ),
        dict(
            goals=["discussion"],
            calculations=[dict(op="multiply", args=[2, 5, 6]), dict(op="sum", args=["C1", 4])],
            answer="Under your assumptions [C2].",
        ),
    )
    r = await service.run(Ask(message="Budget for 2 times 5 times 6 plus 4?"), synthetic)
    assert r.execution.tool_calls == 3 and "64" in r.answer
    assert "denominator" in str(service.provider.seen[1].feedback)


async def test_wait_for_rank_before_drilling_into_a_group(synthetic: Callable) -> None:
    service = agent(
        dict(
            goals=["ranking"],
            queries=[
                dict(group_by=["category"]),
                dict(group_by=["borough"], categories=["Noise - Residential"]),
            ],
        ),
        dict(goals=["ranking"], queries=[dict(group_by=["borough"], focus="E1.1")]),
        dict(
            goals=["ranking"],
            answer="Total [E1.1.count]. By area [E2.1.count].",
            sources=["E1", "E2"],
        ),
    )
    r = await service.run(Ask(message="Rank categories then split the top by borough."), synthetic)
    assert any(e["event"] == "awaiting_observation" for e in r.execution.events)
    assert [t["batch"] for t in r.execution.timeline] == [1, 2]
    assert service.provider.seen[2].evidence[-1].query.categories == ["Rodent"]


def test_each_lag_peak_requires_its_own_series() -> None:
    from backend.app.ai.study_review import check_local_cells

    panels = [
        StudyResult(
            id=f"W{i}",
            query=Study(operation="association", lags=[0, 1]),
            stations=[],
            rows=[
                Facts(label="series", series=0, lag=j, metrics={"pearson": v, "n": 25})
                for j, v in enumerate(values)
            ],
        )
        for i, values in enumerate(((0.83, 0.7), (0.1, 0.9)), 1)
    ]
    with pytest.raises(InvalidAction, match="strongest lag"):
        check_local_cells(
            "Both were strongest after a day ([W1.2.pearson] and [W2.2.pearson]).", panels
        )
    check_local_cells("最强的分别是 [W1.1.pearson]、[W2.2.pearson]。", panels)


async def test_rejected_join_not_a_missing_population(
    synthetic: Callable, monkeypatch: pytest.MonkeyPatch
) -> None:
    from backend.app.ai.profiles import Profile
    from backend.app.ai.workspace import Workspace

    reads = []

    async def read_rate(self: Workspace, q: Profile, event: dict) -> None:
        reads.append(q)
        event.update(status="unavailable")

    monkeypatch.setattr(Workspace, "profile", read_rate)
    service = agent(
        dict(
            goals=["normalization", "volume"],
            profiles=[dict(denominator="population", wrong_key="hidden")],
            queries=[dict(boroughs=["BRONX"])],
        ),
        dict(
            goals=["volume"],
            answer="Cannot be measured. Total [E1.total].",
            missing=["normalization"],
            blocked="missing_data",
        ),
        *[
            dict(
                goals=["volume"],
                answer="Total [E1.total].",
                missing=["normalization"],
                blocked="missing_data",
            )
        ]
        * 3,
    )
    r = await service.run(
        Ask(message="Bronx 311 requests per thousand residents in March 2025?"), synthetic
    )
    assert len(reads) == 1 and reads[0].boroughs == ["BRONX"] and reads[0].scale == 1000
    assert reads[0].start == "2025-03-01" and reads[0].denominator == "population"
    assert "wrong_key" not in str(r.execution.events)
    assert "allowed fields" in str(service.provider.seen[1].feedback)
