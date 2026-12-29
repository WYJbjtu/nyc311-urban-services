"""Deterministic planner, conversation and disclosure tests. No network or active edition."""

import json
from collections.abc import Callable
from pathlib import Path

import pytest
from pydantic import ValidationError

from backend.app.ai import rentals, transit_tools
from backend.app.ai.decisions import Ask, Brief, Context, Decision
from backend.app.ai.geography import PublicArea
from backend.app.ai.rentals import Rental, RentalResult, RentalRow
from backend.app.ai.semantic import InvalidAction
from backend.app.ai.study_review import study_text
from backend.app.ai.transit_tools import Transit, TransitResult, TransitRow, map_link
from tests.test_analyst import agent


def commute(query: Transit, eid: str, candidates: dict[str, PublicArea]) -> TransitResult:
    return TransitResult(
        id=eid,
        query=query,
        date=query.service_date("2026-12-16"),
        edition="sample",
        note="Static schedule, not live",
        checked=7,
        destination="Terminal",
        rows=[
            TransitRow(
                label="Sample Square",
                borough="BROOKLYN",
                district=302,
                area=PublicArea(
                    name="Sample Square",
                    borough="BROOKLYN",
                    district=302,
                    note="public",
                    anchor=(-73.987654, 40.678912),
                ),
                metrics={"median": 22, "max": 26, "min": 18, "transfers": 1},
                routes=["A", "D"],
                samples=[22, 18, 26],
                within=True,
                link="#/explore?metric=transit&origin=local-anchor",
            )
        ],
    )


def sample_rent(q: Rental, eid: str, places: list[PublicArea]) -> RentalResult:
    assert [p.name for p in places] == ["Sample Square"]
    return RentalResult(
        id=eid,
        query=q,
        definition="synthetic",
        attribution="local only",
        rows=[
            RentalRow(
                region_id="sensitive-provider-id",
                label="Restricted market name",
                period="2026-11",
                bedrooms=0,
                place=places[0].name,
                metrics={"asking": 1857, "gap": -143},
            )
        ],
    )


@pytest.mark.anyio
async def test_scope_before_local_rent_and_revision_without_disclosure(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def no_db(work: Callable) -> None:
        pytest.fail("No 311 operation selected")

    monkeypatch.setattr(transit_tools, "analyze", commute)
    monkeypatch.setattr(rentals, "analyze", sample_rent)
    action = {
        "operation": "compare",
        "destination": "Terminal",
        "max_transfers": 1,
        "modes": ["subway"],
        "time": "07:30",
        "limit_min": 30,
    }
    goals = ["transit", "rentals"]
    answer = dict(goals=goals, sources=["T1", "R1"], answer="样本通勤中位数 [T1.1.median] 分钟。")
    model = agent(
        dict(goals=goals, transit=[action], rentals=[{"budget": 2000, "bedrooms": [0]}]),
        answer,
        dict(
            goals=goals,
            purpose="revise",
            transit=[{"previous": 1, "day": "saturday", "limit_min": 45}],
            rentals=[{}],
        ),
        answer,
    )
    session = {"session_id": "a", "conversation_id": "b"}
    first = await model.run(Ask(message="租房预算2000，查通勤。"), no_db, **session)
    assert first.status == "success" and "$1,857" in first.answer and "22" in first.answer
    assert first.execution.published_ids == ["R1", "T1"]
    assert first.execution.tool_calls == 2
    second = await model.run(
        Ask(message="改成周六，放宽到45分钟，预算不变。", parent=first.parent), no_db, **session
    )
    assert second.status == "success" and second.rentals[0].query.budget == 2000
    q = second.transit[0].query
    assert (q.time, q.day, q.destination, q.modes, q.max_transfers, q.limit_min) == (
        "07:30",
        "saturday",
        "Terminal",
        ["subway"],
        1,
        45,
    )
    assert second.transit[0].date == "2026-12-19"
    for brief in model.provider.seen:
        wire = json.loads(brief.payload("test"))["messages"][1]["content"]
        for term in (
            "73.987654",
            "40.678912",
            "Restricted market name",
            "sensitive-provider-id",
            "1857",
            "-143",
            "local-anchor",
        ):
            assert term not in wire


def test_transit_slot_binding_and_map_identity() -> None:
    result = commute(Transit(operation="compare", destination="Terminal"), "T1", {})
    verified, refs = study_text("Median [T1.1.median] min.", [], transit=[result])
    assert "22" in verified and refs == ["T1.1.median"]
    for text in (
        "Median 123 minutes.",
        "[T1.1.price]",
        "[T2.1.min]",
        "[T1.1.max]%",
        "全程无障碍。",
    ):
        with pytest.raises(InvalidAction):
            study_text(text, [], transit=[result])
    link = map_link(
        {"time": "09:10", "modes": ["ferry", "bus"], "typical": False}, "a&b", "ferry:1"
    )
    assert "modes=ferry%2Cbus" in link and "origin=a%26b" in link and "typical=false" in link
    brief = Brief(
        question="Find reachable areas",
        context=Context(),
        evidence=[],
        objectives=["transit"],
        transit_results=[result],
    )
    assert "#" not in json.dumps(result.public())
    assert "transit_results" in brief.payload("test").decode()
    result.rows[0].routes = ["8"]
    assert study_text("08:00 出发，可乘 8 号线。", [], transit=[result])[1] == []
    for false in ("08:09 出发。", "乘 6 号线。", "步行 8 分钟。"):
        with pytest.raises(InvalidAction):
            study_text(false, [], transit=[result])


def test_update_one_origin_replaces_list_without_dropping_restrictions() -> None:
    prior = Transit(operation="compare", origins=["A", "B"], destination="C", modes=["bus"])
    changed = Transit(previous=1, origin="D").apply([prior])
    assert (changed.origin, changed.origins, changed.modes) == ("D", [], ["bus"])
    many = Transit(previous=1, origins=["E", "F"]).apply([changed])
    assert many.origin is None and many.destination == "C" and many.origins == ["E", "F"]


@pytest.mark.anyio
async def test_ambiguous_transit_prompts_instead_of_reporting_outage(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from backend.app.services.transit_geo import UnresolvedPlace

    def ambiguous(*args: object) -> None:
        raise UnresolvedPlace("Choose a campus")

    async def no_db(work: Callable) -> None:
        pytest.fail("No database question")

    monkeypatch.setattr(transit_tools, "analyze", ambiguous)
    action = dict(goals=["transit"], transit=[dict(operation="compare", destination="University")])
    planner = agent(action, action)
    reply = await planner.run(Ask(message="Compare morning commutes to the university."), no_db)
    assert reply.status == "clarify" and reply.pending.slot == "area"
    assert "campus" in reply.answer and reply.execution.failure == "no_progress"


def test_wide_public_commute_join_keeps_commercial_rows_local(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def monthly(q: Rental, result: RentalResult, sites: list[PublicArea], rows: list) -> None:
        row = sample_rent(q, "R1", sites).rows[0]
        result.rows = [row] * 241

    monkeypatch.setattr(rentals, "monthly", monthly)
    monkeypatch.setattr(
        rentals, "edition", lambda key: ({"sha256": "test", "observed_at": "today"}, [])
    )
    area = commute(Transit(operation="compare"), "T1", {}).rows[0].area
    assert area
    with pytest.raises(InvalidAction):
        rentals.analyze(Rental(), "R1", [area])
    area = area.model_copy(update={"transit_stop": "subway:X"})
    result = rentals.analyze(Rental(), "R1", [area])
    assert len(result.rows) == 241 and "1857" not in json.dumps(result.public())


def test_scheduled_direction_and_selected_public_stop_without_geometry(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from backend.app.services import transit, transit_store

    status = {"edition": "test", "default_date": "2026-12-23"}
    monkeypatch.setattr(transit_store, "accepted", lambda: (tmp_path, {"status": status}))
    selected = PublicArea(
        name="Station",
        borough="BROOKLYN",
        district=302,
        note="public",
        anchor=(-73.987654, 40.678912),
        transit_stop="subway:station",
    )

    def journey(**params: object) -> dict:
        assert params["origin"] == selected.transit_stop
        assert params["typical"] is False
        assert params["date"] == "2026-12-26"
        leg = dict(
            mode="subway",
            route="D",
            headsign="Terminus",
            from_name="Station",
            to_name="Terminus",
            departure="08:02:00",
            arrival="08:12:00",
            minutes=10,
            wait_min=2,
            points=[selected.anchor],
            trip_id="internal-trip",
        )
        option = dict(minutes=12, ride_min=10, wait_min=2, walk_min=0, transfers=0, legs=[leg])
        return dict(
            edition="test",
            note="Scheduled",
            origin=dict(name="Station", id=params["origin"]),
            destination=dict(name="Terminus", id="subway:dest"),
            journeys=[option, option],
        )

    monkeypatch.setattr(transit, "journey", journey)
    result = transit_tools.analyze(
        Transit(operation="journey", origin="P1", destination="Terminus", date="2026-12-26"),
        "T1",
        {"P1": selected},
    )
    assert result.rows[1].legs[0].headsign == "Terminus"
    assert "alternative=1" in result.rows[1].link
    assert "typical=false" in result.rows[1].link
    wire = json.dumps(result.public())
    assert all(k not in wire for k in ("internal-trip", "points", "73.987654", "#/explore"))


def test_unknown_and_private_actions_rejected() -> None:
    for extra in (
        dict(origin="123 Example Street"),
        dict(origin="-73.99, 40.75"),
        dict(time="24:01"),
        dict(lon=-73),
        dict(modes=["car"]),
        dict(max_transfers=-1),
    ):
        with pytest.raises(ValidationError):
            Transit(operation="journey", destination="Station", **extra)
    with pytest.raises(InvalidAction):
        Transit(previous=2).apply([])
    d = Decision.from_wire(
        dict(goals=["transit"], transit=[dict(operation="coverage")], answer="invented")
    )
    assert d.transit and not d.answer
