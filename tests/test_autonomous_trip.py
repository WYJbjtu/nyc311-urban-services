"""An area clarification can precede the first model-proposed trip."""

import json
from collections.abc import Callable

import pytest

from backend.app.ai import transit_tools
from backend.app.ai.decisions import Ask
from backend.app.ai.endpoints import confirm, pending_hints, pending_limits, resume_limits
from backend.app.ai.transit_tools import Transit
from tests.test_analyst import agent
from tests.test_transit_assistant import commute


@pytest.mark.anyio
async def test_proactive_clarification_retains_explicit_but_unproposed_limits(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def forbidden(work: Callable) -> None:
        pytest.fail("Unexpected database read")

    monkeypatch.setattr(transit_tools, "analyze", commute)
    action = dict(
        operation="journey",
        origin="Penn Station",
        destination="Lincoln Center",
        modes=["subway", "bus"],
        time="08:00",
    )
    engine = agent(
        dict(goals=["transit"], answer="哪个校区？", clarify={"slot": "area"}),
        dict(goals=["transit"], purpose="resume", transit=[action]),
        dict(goals=["transit"], sources=["T1"], answer="参考班表如下。"),
    )
    session = {"session_id": "reader", "conversation_id": "branch"}
    a = await engine.run(
        Ask(
            message="工作日早上 08:20 从 Penn Station 去福特汉姆大学开会，"
            "只坐地铁，最多一次换乘。还没定校区。"
        ),
        forbidden,
        **session,
    )
    assert a.status == "clarify" and not a.transit
    b = await engine.run(
        Ask(message="Lincoln Center 校区。", parent=a.parent), forbidden, **session
    )
    q = b.transit[0].query
    assert q.destination == "Fordham University Lincoln Center Campus, Manhattan"
    assert (q.modes, q.max_transfers, q.time, q.day) == (["subway"], 1, "08:20", "weekday")
    wire = json.loads(engine.provider.seen[1].payload("test"))["messages"][1]["content"]
    limits = json.loads(wire)["context"]["pending_trip_limits"]
    assert limits == dict(modes=["subway"], max_transfers=1, time="08:20", day="weekday")
    assert "开会" not in wire


def test_selective_changes_and_exclusions() -> None:
    pending = pending_limits(
        "Subway only, at most one transfer. Weekdays at 8:00 am. Not sure which campus.", None
    )
    assert pending and pending.modes == ["subway"]
    trip = Transit(operation="journey", time="09:20", date="2026-12-23")
    changed = resume_limits(trip, "Bus only instead. Saturday at 2:15 pm.", pending)
    assert (changed.day, changed.date, changed.time, changed.max_transfers, changed.modes) == (
        "saturday",
        None,
        "14:15",
        1,
        ["bus"],
    )
    broader = resume_limits(trip, "Buses are OK too, unlimited transfers.", pending)
    assert broader.modes == [] and broader.max_transfers == 3
    dated = resume_limits(trip, "Make it 2026-12-24.", pending)
    assert dated.day is None and dated.date == "2026-12-24" and not dated.typical
    unrelated = Transit(operation="nearby")
    assert resume_limits(unrelated, "Check nearby stops.", pending) == unrelated
    assert pending_limits("Arrive at 08:05 or 08:30.", None) is None
    assert pending_limits("Arrive at 08:05.", None) is None
    assert pending_limits("Not by subway.", None) is None
    same = resume_limits(trip, "Keep the subway and transfer constraints.", pending)
    assert same.modes == ["subway"] and same.max_transfers == 1
    kept = pending_limits("周六早上 08:00，通勤最多 300 分钟，只坐地铁。", None)
    assert kept and kept.model_dump(exclude_unset=True) == dict(
        modes=["subway"], day="saturday", time="08:00"
    )


@pytest.mark.parametrize("field", ["origin", "destination"])
def test_pending_school_requires_explicit_campus_or_clear_substitute(field: str) -> None:
    prior = Transit(operation="journey", **{field: "Fordham University"})
    venue = prior.model_copy(update={field: "Lincoln Center"})
    for message in ("Lincoln Center campus.", "确定是 Lincoln Center 校区。"):
        applied, prompt = confirm(venue, message, prior, {})
        assert (
            not prompt
            and getattr(applied, field) == "Fordham University Lincoln Center Campus, Manhattan"
        )
    for message in (
        "Not sure about Lincoln Center campus.",
        "Lincoln Center or Rose Hill campus?",
        "Lincoln Center",
    ):
        _, prompt = confirm(venue, message, prior, {})
        assert prompt
    other = prior.model_copy(update={field: "Yankee Stadium"})
    assert confirm(other, "Go to Yankee Stadium instead.", prior, {}) == (other, None)
    assert confirm(venue, "Go to Lincoln Center instead.", prior, {}) == (venue, None)
    assert confirm(venue, "Lincoln Center campus.", None, {}) == (venue, None)
    no_roles = Transit(operation="journey", origin="Grand Central", destination="Penn Station")
    hints = pending_hints("From Penn Station to Fordham University.")
    assert confirm(no_roles, "Lincoln Center campus.", None, {}, hints)[1]
    assert confirm(no_roles, "Lincoln Center campus. Keep Penn Station.", None, {}, hints)[1]


@pytest.mark.anyio
async def test_restatement_needs_no_previous_index_to_disambiguate_campus(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def forbidden(work: Callable) -> None:
        pytest.fail("Unexpected database read")

    monkeypatch.setattr(transit_tools, "analyze", commute)
    trip = dict(operation="journey", origin="Penn Station", destination="Fordham University")
    engine = agent(
        dict(goals=["transit"], transit=[trip]),
        dict(goals=["transit"], transit=[{**trip, "destination": "Lincoln Center"}]),
        dict(goals=["transit"], sources=["T1"], answer="参考班表如下。"),
    )
    session = {"session_id": "a", "conversation_id": "b"}
    first = await engine.run(
        Ask(message="工作日早上 08:20 从 Penn Station 去福特汉姆大学，只坐地铁。校区未定。"),
        forbidden,
        **session,
    )
    assert first.status == "clarify"
    second = await engine.run(
        Ask(message="确定是 Lincoln Center 校区。", parent=first.parent), forbidden, **session
    )
    q = second.transit[0].query
    assert q.destination == "Fordham University Lincoln Center Campus, Manhattan"
    assert q.origin == "Penn Station" and q.modes == ["subway"] and q.time == "08:20"
