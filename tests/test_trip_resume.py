"""Exercise the clarification boundary with a scripted planner and real dispatcher.

The opt-in section reads the pinned public timetable without provider or network calls.
"""

import json
from datetime import time

import pytest
from fastapi import HTTPException

from backend.app.ai import endpoints, transit_tools, trip_resume
from backend.app.ai.decisions import Ask
from backend.app.ai.journey_review import itinerary
from backend.app.ai.privacy import public_question
from backend.app.ai.transit_tools import Transit
from backend.app.db.edition import research
from backend.app.services import transit_geo, transit_store
from tests.test_ai import forbidden
from tests.test_analyst import agent
from tests.test_transit_assistant import commute

SESSION = dict(session_id="reader", conversation_id="journey")
TRIP = dict(
    operation="journey",
    origin="Woodside 61 St",
    destination="Fordham University",
    modes=["subway"],
    date="2026-12-29",
    time="08:15",
)
ASK = "从 Woodside 61 St 到 Fordham University，2026年12月29日早上08:15出发，只乘地铁。"
PLAN = dict(goals=["transit"], transit=[TRIP])
SYNTHESIS = dict(goals=["transit"], answer="班表显示全程约 [T1.1.minutes] 分钟。", sources=["T1"])
SUMMARY = dict(goals=["transit"], answer="Scheduled alternatives are shown.", sources=["T1"])


@pytest.mark.anyio
@pytest.mark.parametrize("choice", ["ui", "Lincoln Center 校区", "第一个", "Manhattan"])
async def test_execute_before_synthesis_and_reject_stale_choices(
    monkeypatch: pytest.MonkeyPatch, choice: str
) -> None:
    monkeypatch.setattr(transit_tools, "analyze", commute)
    planner = agent(PLAN, SUMMARY)
    first = await planner.run(Ask(message=ASK), forbidden, **SESSION)
    assert first.status == "clarify" and len(first.choices) == 2
    key = next(k for k, text in first.choices.items() if "Lincoln Center" in text)
    assert not first.transit
    with pytest.raises(HTTPException, match="choice_expired"):
        await planner.run(
            Ask(parent=first.parent, message="Yes", choice="P1234"), forbidden, **SESSION
        )
    selected = await planner.run(
        Ask(
            message=first.choices[key] if choice == "ui" else choice,
            parent=first.parent,
            choice=key if choice == "ui" else None,
        ),
        forbidden,
        **SESSION,
    )
    result = selected.transit[0]
    assert "Lincoln Center Campus" in result.query.destination
    assert result.query.origin == TRIP["origin"]
    assert result.date == TRIP["date"]
    assert result.query.time == TRIP["time"] and result.query.modes == TRIP["modes"]
    assert not selected.pending
    assert selected.execution.timeline[0]["batch"] == 0
    assert planner.provider.seen[1].transit_results == [result]
    assert "public_endpoint" in selected.execution.evidence_reuse
    packet = json.loads(planner.provider.seen[1].payload("test"))["messages"][1]["content"]
    assert "anchor" not in json.loads(packet)["candidates"][key]
    assert "pending_choices" not in packet


@pytest.mark.anyio
@pytest.mark.parametrize("confirmation", ["yes", "确认"])
async def test_confirmation_only_resolves_a_unique_offer(
    monkeypatch: pytest.MonkeyPatch, confirmation: str
) -> None:
    monkeypatch.setattr(transit_tools, "analyze", commute)
    first_step = dict(goals=["transit"], clarify={"slot": "area"}, answer="Confirm NYU Tandon?")
    planner = agent(first_step, SUMMARY)
    first = await planner.run(
        Ask(
            message="From Penn Station to NYU Tandon on December 29, 2026 at 08:15 by subway. "
            "At most one transfer."
        ),
        forbidden,
        **SESSION,
    )
    assert len(first.choices) == 1
    final = await planner.run(Ask(message=confirmation, parent=first.parent), forbidden, **SESSION)
    query = final.transit[0].query
    assert query.origin == "Penn Station" and "Tandon" in query.destination
    assert (query.date, query.time, query.max_transfers, query.modes) == (
        "2026-12-29",
        "08:15",
        1,
        ["subway"],
    )
    assert query.operation == "journey" and final.execution.tool_calls == 1
    choices = trip_resume.options(Transit(**TRIP))[1]
    assert (
        trip_resume._selection(confirmation, dict(zip(("P1", "P2"), choices, strict=True))) is None
    )


@pytest.mark.anyio
@pytest.mark.parametrize("explicit", [True, False])
async def test_all_verified_branches_can_be_measured_without_guessing(
    monkeypatch: pytest.MonkeyPatch, explicit: bool
) -> None:
    monkeypatch.setattr(transit_tools, "analyze", commute)
    actions = (
        [{**TRIP, "alternatives": True}]
        if explicit
        else [
            {**TRIP, "destination": "Fordham Lincoln Center"},
            {**TRIP, "destination": "Fordham Rose Hill"},
        ]
    )
    planner = agent(
        dict(goals=["transit"], transit=actions),
        {**SUMMARY, "sources": ["T1", "T2"]},
    )
    reply = await planner.run(
        Ask(message="Compare both campuses from Woodside 61 St to Fordham University."),
        forbidden,
        **SESSION,
    )
    assert not reply.pending and len(reply.transit) == 2
    sites = planner.provider.seen[1].candidates
    assert {sites[r.query.destination].borough for r in reply.transit} == {"BRONX", "MANHATTAN"}
    assert all(event["conditional"] for event in reply.execution.timeline)


def test_correction_and_user_supplied_access_limit() -> None:
    initial = Transit(**{**TRIP, "destination": "Fordham Lincoln Center"})
    corrected, prompt = endpoints.confirm(initial, "Actually, the Rose Hill campus.", initial, {})
    assert not prompt and "Rose Hill" in corrected.destination
    assert corrected.origin == initial.origin and corrected.time == initial.time
    pending = endpoints.pending_limits("2026年12月29日，步行最多1公里。", None)
    assert pending.date == TRIP["date"] and pending.walk_m == 1000
    route = endpoints.resume_limits(initial, "Confirmed.", pending)
    assert "walk_m" in route.model_fields_set
    assert "walk_m" in Transit(previous=1).apply([route]).model_fields_set
    assert "walk_m" not in Transit(previous=1).apply([initial]).model_fields_set


def test_scheduled_timestamp_remains_distinct_from_private_identifiers() -> None:
    text = "Subway on 2026-12-29 08:15 from Woodside 61 St to NYU"
    assert public_question(text)
    assert public_question("Subway from Woodside 61 St to Canal St")
    assert not public_question("Subway from Woodside 61 St to 123 Main St")
    assert not public_question(text.replace("12-29", "13-29"))
    assert not public_question("2026-12-29 08:15")
    for extra in ("123 Main St", "212-555-0100", "1234567890", "40.71, -73.92"):
        assert not public_question(f"{text}, {extra}")


requires_timetable = pytest.mark.skipif(not research(), reason="opt-in accepted local timetable")


@requires_timetable
@pytest.mark.anyio
async def test_real_timetable_bilingual_branch_and_access() -> None:
    root = transit_store.active()
    assert (
        transit_geo.resolve(root, TRIP["origin"])["id"]
        == transit_geo.resolve(root, "61 St-Woodside")["id"]
    )
    planner = agent(
        dict(goals=["transit"], clarify={"slot": "area"}, answer="哪个校区？"),
        SYNTHESIS,
        SYNTHESIS,
    )
    first = await planner.run(Ask(message=ASK), forbidden, **SESSION)
    assert len(first.choices) == 2
    results = []
    for key, label in first.choices.items():
        reply = await planner.run(
            Ask(message=label, choice=key, parent=first.parent), forbidden, **SESSION
        )
        trip = reply.transit[0]
        assert trip.query.destination.startswith("place:")
        assert trip.rows and trip.rows[0].legs
        assert all(leg.mode in {"walk", "subway"} for leg in trip.rows[0].legs)
        assert trip.query.date == TRIP["date"] and trip.query.time == TRIP["time"]
        assert trip.rows[0].legs[-1].to_name == trip.destination
        # Independent clock arithmetic on every route. No use of scanner costs.
        for row in trip.rows:
            leave = time.fromisoformat(trip.query.time)
            arrival = time.fromisoformat(row.legs[-1].arrival)
            seconds = (arrival.hour - leave.hour) * 3600 + (arrival.minute - leave.minute) * 60
            assert row.metrics["minutes"] == round((seconds + arrival.second) / 60, 2)
            assert row.metrics["transfers"] == len(row.routes) - 1
            assert row.metrics["walk_min"] == pytest.approx(
                sum(leg.minutes for leg in row.legs if leg.mode == "walk"), abs=0.02
            )
        assert trip.destination in label
        text, refs = itinerary(trip, True)
        assert trip.destination in text and "T1.1.minutes" in refs and " < " not in text
        assert reply.execution.timeline[0]["batch"] == 0
        results.append(trip)
    assert len({t.query.destination for t in results}) == 2
    blocked = transit_tools.analyze(
        Transit(**{**TRIP, "destination": "Fordham Rose Hill", "walk_m": 1000}), "T1", {}
    )
    assert blocked.access_issue == "destination_access" and not blocked.rows
    assert not blocked.extended_access
    assert any(r.extended_access for r in results)


@requires_timetable
@pytest.mark.anyio
@pytest.mark.parametrize("direct", [False, True])
async def test_real_ambiguous_station_choice_executes(direct: bool) -> None:
    planner = agent(
        dict(goals=["transit"], clarify={"slot": "area"}, answer="Which Canal St station?")
        if direct
        else {**PLAN, "transit": [{**TRIP, "destination": "Canal St"}]},
        SYNTHESIS,
    )
    first = await planner.run(
        Ask(message="From Woodside 61 St to Canal St by subway at 08:15."), forbidden, **SESSION
    )
    key = next(k for k, label in first.choices.items() if "A/C/E" in label)
    second = await planner.run(Ask(parent=first.parent, message="A train"), forbidden, **SESSION)
    saved = planner.memory.entries[first.parent].context.pending_places[key]
    assert second.transit[0].query.destination == saved.transit_stop
    assert second.transit[0].rows and not second.pending


@requires_timetable
def test_real_unavailable_site_and_conditional_alternative() -> None:
    unknown = Transit(**{**TRIP, "destination": "Unverified Unlisted Site XYZ"})
    with pytest.raises(transit_geo.UnresolvedPlace):
        transit_tools.analyze(unknown, "T1", {})
    # A validated public site with no network path is a different failure.
    isolated = Transit(**{**TRIP, "destination": "Queens College", "walk_m": 0})
    result = transit_tools.analyze(isolated, "T1", {})
    assert result.destination and not result.rows and result.access_issue == "destination_access"


@requires_timetable
@pytest.mark.anyio
async def test_real_correction_to_sibling_preserves_typed_trip() -> None:
    planner = agent(
        PLAN,
        SYNTHESIS,
        dict(goals=["transit"], purpose="revise", transit=[dict(previous=1)]),
        SYNTHESIS,
    )
    first = await planner.run(Ask(message=ASK), forbidden, **SESSION)
    second = await planner.run(
        Ask(message="Lincoln Center 校区", parent=first.parent), forbidden, **SESSION
    )
    third = await planner.run(
        Ask(message="改成 Rose Hill 校区。", parent=second.parent), forbidden, **SESSION
    )
    original = second.transit[0]
    corrected = third.transit[0]
    assert "Lincoln Center" in original.destination and "Rose Hill" in corrected.destination
    assert corrected.rows and corrected.date == original.date
    assert corrected.query.time == original.query.time
    assert corrected.query.origin == original.query.origin
    assert corrected.query.modes == original.query.modes


@pytest.mark.anyio
@pytest.mark.parametrize(
    "preference", ["请先让我选校区，再计算行程。", "Let me choose the campus first."]
)
async def test_explicit_order_overrides_a_conditional_proposal(
    monkeypatch: pytest.MonkeyPatch, preference: str
) -> None:
    def forbidden_journey(*_: object) -> None:
        pytest.fail("User chose to select before scheduling")

    monkeypatch.setattr(transit_tools, "analyze", forbidden_journey)
    planner = agent({**PLAN, "transit": [{**TRIP, "alternatives": True}]})
    reply = await planner.run(Ask(message=ASK + preference), forbidden, **SESSION)
    assert reply.status == "clarify" and len(reply.choices) == 2
    assert not reply.transit


@requires_timetable
@pytest.mark.anyio
async def test_real_hard_limit_preserves_one_alternative() -> None:
    planner = agent(
        {**PLAN, "transit": [{**TRIP, "alternatives": True, "walk_m": 1000}]},
        dict(
            goals=["transit"],
            answer="到 Lincoln Center 约 [T1.1.minutes] 分钟。"
            "Rose Hill 在指定的步行上限内无法连接到地铁。",
            sources=["T1", "T2"],
        ),
    )
    reply = await planner.run(
        Ask(message=ASK + "比较两个校区，步行最多1公里。"), forbidden, **SESSION
    )
    first, second = reply.transit
    assert first.rows and not second.rows
    assert second.access_issue == "destination_access"
    assert not second.extended_access
    assert first.id + ".1.minutes" in reply.study_references
