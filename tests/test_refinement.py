"""Offline product regressions: the planner, not the name index, selects a site."""

import json
from collections.abc import Callable

import pytest
from pydantic import ValidationError

from backend.app.ai import place_tools, semantic, streets, weather
from backend.app.ai.acs_metrics import MEASURES
from backend.app.ai.datasets import Facts, Point, Study, StudyResult
from backend.app.ai.decisions import Ask, Decision
from backend.app.ai.geography import PublicArea, extract
from backend.app.ai.grounding import bind
from backend.app.ai.meaning import objective
from backend.app.ai.place_tools import Discovery, PlaceSearch
from backend.app.ai.semantic import Query, Row, Table, summarize
from backend.app.ai.study_review import review_studies, study_text
from backend.app.ai.weather_stats import period
from tests.test_analyst import agent
from tests.test_analyst import synthetic as synthetic
from tests.test_phase2b import acs as acs
from tests.test_presentation import housing, trace

pytestmark = pytest.mark.anyio


def point(name: str, code: int) -> PublicArea:
    return PublicArea(
        name=name,
        borough="MANHATTAN",
        district=code,
        note="verified point",
        anchor=(-73.987654, 40.765432),
    )


def test_free_text_cannot_be_a_search_filter_or_bypass_privacy() -> None:
    for name in ["123 West 86th Street", "my mailbox is a@example.com", "40.74912, -73.98765"]:
        with pytest.raises(ValidationError):
            PlaceSearch(name=name)
    decision = Decision.from_wire(
        {
            "search_places": [{"name": "Civic Hall"}],
            "queries": [{}],
            "answer": "Wrong place",
            "use_places": ["P9"],
        }
    )
    assert decision.search_places and not (
        decision.answer or decision.queries or decision.use_places
    )
    assert not extract("Manhattan, near West 116th Street").numbers
    assert not extract("Brooklyn 3rd Avenue").numbers
    assert extract("Brooklyn District 3").numbers == (3,)


async def test_plan_search_choose_repair_and_project(
    synthetic: Callable, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(place_tools, "search", lambda term: [point("Civic Hall", 104)])
    service = agent(
        {"search_places": [{"name": "Civic Hall"}]},
        {"use_places": ["P9"], "goals": ["mix"], "queries": [{"group_by": ["category"]}]},
        {
            "use_places": ["P1"],
            "goals": ["mix"],
            "queries": [{"group_by": ["category"], "districts": [112]}],
        },
        {
            "goals": ["mix"],
            "sources": ["E1"],
            "answer": "Check for pests first. The leading category makes up [E1.1.share].",
            "visuals": ["E1", "E1", "E42"],
        },
    )
    result = await service.run(Ask(message="What should I check near Civic Hall?"), synthetic)
    assert result.status == "success"
    assert result.visuals == ["E1"] and result.evidence[0].query.districts == [104]
    assert result.execution.tool_calls == 2 and len(result.execution.operations) == 1
    assert "Community District 4 (104)" in result.details and "104" not in result.answer
    assert "Civic Hall" not in result.execution.model_dump_json()
    brief = service.provider.seen[1]
    assert brief.search_results == [["P1"]] and not brief.evidence
    data = json.loads(json.loads(brief.payload("script"))["messages"][-1]["content"])
    assert data["candidates"]["P1"]["display"].endswith("Community District 4")
    assert "anchor" not in data["candidates"]["P1"] and "73.987654" not in str(data)
    assert service.provider.seen[2].feedback and not service.provider.seen[2].evidence


async def test_resume_ambiguous_site_keeps_goal_but_not_prose(
    synthetic: Callable, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(
        place_tools, "search", lambda _: [point("East campus", 108), point("West campus", 109)]
    )
    service = agent(
        {"goals": ["mix"], "search_places": [{"name": "Example College"}]},
        {
            "goals": ["mix"],
            "clarify": {
                "slot": "area",
                "question": "East or West campus?",
                "options": ["P1", "P2"],
            },
        },
        {"goals": ["mix"], "use_places": ["P2"], "queries": [{"group_by": ["category"]}]},
        {
            "goals": ["mix"],
            "answer": "Check the rental for pests. Rodent reports account for [E1.1.share].",
            "sources": ["E1"],
            "visuals": [],
        },
    )
    ids = dict(session_id="test", conversation_id="test")
    a = await service.run(
        Ask(message="Any tips for renting near Example College? I care about parking."),
        synthetic,
        **ids,
    )
    assert (
        a.status == "clarify" and a.answer == "East or West campus?" and not a.execution.operations
    )
    b = await service.run(Ask(message="The west campus", parent=a.parent), synthetic, **ids)
    scope = service.provider.seen[2]
    assert scope.context.pending and set(scope.context.discussion_topics) >= {
        "relocation",
        "parking",
    }
    assert "mix" in scope.context.goals and "Example College" not in scope.model_dump_json()
    assert "73.987654" not in scope.payload("script").decode()
    assert b.status == "success" and b.execution.resumed and b.evidence[0].query.districts == [109]


async def test_explicit_borough_conflict_does_not_dispatch(
    synthetic: Callable, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(place_tools, "search", lambda _: [point("North campus", 108)])
    service = agent(
        {"search_places": [{"name": "North campus"}]},
        {"goals": ["volume"], "use_places": ["P1"], "queries": [{}]},
        {"goals": ["geography"], "answer": "Which campus in Queens?", "clarify": {"slot": "area"}},
    )
    result = await service.run(
        Ask(message="Request totals near the North campus in Queens?"), synthetic
    )
    assert result.status == "clarify" and not result.execution.operations
    assert service.provider.seen[2].feedback


async def test_retarget_then_compare_replaces_one_sided_history(
    synthetic: Callable, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(
        place_tools, "search", lambda term: [point(term.name, 101 if "North" in term.name else 104)]
    )

    def search(name: str) -> dict:
        return {"goals": ["mix"], "search_places": [{"name": name}]}

    action = {"goals": ["mix"], "use_places": ["P1"], "queries": [{"group_by": ["category"]}]}

    def answer(eid: str) -> dict:
        return {
            "goals": ["mix"],
            "sources": [eid],
            "answer": f"First check the windows. Rodent reports: [{eid}.1.share].",
            "topics": ["relocation"],
        }

    service = agent(
        search("North Museum"),
        action,
        answer("E1"),
        search("Art Hall"),
        action,
        answer("E2"),
        {
            "goals": ["mix", "comparison"],
            "queries": [
                {"group_by": ["category"], "districts": [101]},
                {"group_by": ["category"], "districts": [104]},
            ],
        },
        {
            "goals": ["mix", "comparison"],
            "sources": ["E3", "E4"],
            "answer": "The shares are [E3.1.share] and [E4.1.share].",
            "visuals": [],
        },
    )
    ids = dict(session_id="test", conversation_id="test")
    a = await service.run(Ask(message="What about renting near North Museum?"), synthetic, **ids)
    b = await service.run(Ask(message="What about Art Hall?", parent=a.parent), synthetic, **ids)
    assert [t.query.districts for t in b.evidence] == [[104]] and "North Museum" not in b.details
    assert service.provider.seen[5].context.retarget and not any(
        t.reused for t in service.provider.seen[5].evidence
    )
    c = await service.run(
        Ask(message="Compare these two places in a table.", parent=b.parent), synthetic, **ids
    )
    assert not service.provider.seen[6].evidence
    assert c.place_names == {"E3": "North Museum", "E4": "Art Hall"}
    assert c.status == "success" and c.visuals == ["E3", "E4"]
    assert [t.query.districts for t in c.evidence] == [[101], [104]]


async def test_road_grouping_keeps_distinct_contexts(
    synthetic: Callable, monkeypatch: pytest.MonkeyPatch
) -> None:
    road = point("Example Avenue", 101).model_copy(
        update={"kind": "street", "district": None, "nearby": [101, 102]}
    )
    monkeypatch.setattr(place_tools, "search", lambda _: [road])
    service = agent(
        {"search_places": [{"name": road.name}]},
        {
            "goals": ["mix"],
            "use_places": ["P1"],
            "queries": [{"group_by": ["district", "category"]}],
        },
        {
            "goals": ["mix"],
            "answer": "Investigate both. The leading shares are [E1.1.share] and [E2.1.share].",
            "sources": ["E1", "E2"],
            "visuals": ["E1", "E2"],
        },
    )
    result = await service.run(Ask(message="Example Avenue in Manhattan — text only"), synthetic)
    assert result.status == "success" and result.visuals == []
    assert [t.query.districts for t in result.evidence] == [[101], [102]]
    assert all(t.query.group_by == ["category"] for t in result.evidence)
    assert (
        bind("南侧一带投诉有 [E1.1.count] 件。实地听听。", result.evidence, places=[road]).text
        == "实地听听。"
    )
    assert bind(
        "投诉占 [E1.1.share]，说明靠近路口的噪音更大。", result.evidence, places=[road]
    ).rejected
    assert not bind("投诉不能说明靠近路口的噪音更大。", result.evidence, places=[road]).rejected


@pytest.mark.skipif(not streets.INDEX.is_file(), reason="Requires reviewed CSCL index")
def test_cross_street_as_a_clarification_is_a_new_candidate() -> None:
    tool = Discovery()
    tool.resume({f"P{i}": p for i, p in enumerate(streets.search_streets("Broadway"), 1)})
    hits = tool.matches(PlaceSearch(name="West 116th Street", borough="MANHATTAN"))
    assert hits[0].kind == "intersection" and hits[0].district == 109 and "Broadway" in hits[0].name
    assert not tool.resolve(["P999"])


def test_mixed_language_punctuation_and_currency() -> None:
    table = Table(id="E1", query=Query(group_by=["category"]))
    summarize(table, [Row(labels=["Mold"], count=7), Row(labels=["Rodent"], count=3)])
    profile = housing()
    profile.definitions["rent"] = MEASURES["rent"].definition()
    result, feedback = review_studies(
        Decision(
            goals=["demographics"],
            answer="Check windows. There were [E1.1.count] requests; "
            "the [E1.2.rank] most common issue was pests. Rent: [A1.1.rent].",
        ),
        trace("demographics"),
        [],
        [table],
        False,
        False,
        profiles=[profile],
        question="Renting?",
    )
    assert (
        not feedback
        and result.answer
        == "Check windows. There were 7 requests; the 2nd most common issue was pests. "
        "Rent: $1,821."
    )
    for text in ("$[A1.1.rent]", "[A1.1.rent] 美元"):
        assert study_text(text, [], [profile], brief=True)[0] == text.replace(
            "[A1.1.rent]", "1,821"
        )
    assert not bind("The [E1.2.count] most common issues.", [table]).text.endswith(
        "3rd most common issues."
    )


@pytest.mark.parametrize(
    ("variable", "field", "expected"), [("TAVG", "mean_c", 16), ("PRCP", "total_mm", 496)]
)
def test_calendar_month_summaries_require_all_days(
    variable: str, field: str, expected: int
) -> None:
    q = Study(operation="summary", variable=variable, end_inclusive="2025-02-02")
    points = [Point(date=d.isoformat(), value=d.day, contributors=1, derived=0) for d in q.days]
    values = period(points, q)
    assert values[f"month_2025_01_{field}"] == expected and f"month_2025_02_{field}" not in values
    points[4].value = None
    assert f"month_2025_01_{field}" not in period(points, q)
    assert objective("2025年1 – 10 月").period.start == "2025-01-01"


async def test_month_request_is_materialized_from_daily_observations(
    synthetic: Callable, monkeypatch: pytest.MonkeyPatch
) -> None:
    def panel(q: Study, wid: str, totals: object, landmark: tuple | None) -> StudyResult:
        assert q.grain == "day"
        return StudyResult(
            id=wid,
            query=q,
            stations=[],
            rows=[Facts(label="area", metrics={"month_2025_01_mean_c": 1.23456})],
        )

    monkeypatch.setattr(weather, "analyze", panel)
    service = agent(
        {
            "goals": ["weather"],
            "studies": [{"operation": "summary", "variable": "TAVG", "grain": "month"}],
        },
        {
            "goals": ["weather"],
            "answer": "The January mean was [W1.1.month_2025_01_mean_c] °C.",
            "visuals": ["W1"],
        },
    )
    r = await service.run(Ask(message="How cold is it?"), synthetic)
    assert r.status == "success" and "1.2 °C" in r.answer and r.visuals == ["W1"]


async def test_rate_uses_explicit_borough_never_landmark_district(
    acs: object, synthetic: Callable, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(
        semantic, "collect", lambda *args: [Row(labels=["BRONX", "2025-01-01"], count=4)]
    )
    service = agent(
        {"goals": ["normalization"], "profiles": [{"denominator": "population"}]},
        {
            "goals": ["normalization"],
            "profiles": [{"denominator": "population", "boroughs": ["BRONX"]}],
        },
        {"goals": ["normalization"], "answer": "Borough only: [A1.1.rate] per thousand."},
    )
    result = await service.run(
        Ask(message="Can you normalize requests near Yankee Stadium?"), synthetic
    )
    assert result.status == "success" and result.profiles[0].query.boroughs == ["BRONX"]
    assert result.profiles[0].query.districts == [] and len(result.execution.operations) == 1
    assert service.provider.seen[1].feedback
