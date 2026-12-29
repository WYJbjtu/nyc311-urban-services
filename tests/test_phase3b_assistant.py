"""Assistant-only evidence contracts: no live HTTP, no credentials, no model or production DB."""

import json
from collections.abc import Callable
from pathlib import Path

import pytest
from pydantic import ValidationError

from backend.app.ai import housing, rental_text, rentals, transit_context, transit_tools
from backend.app.ai.decisions import Ask, Brief, Context, Decision, Reply, Trace, response_language
from backend.app.ai.semantic import InvalidAction
from backend.app.ai.study_review import restore_transit_findings, review_studies, study_text
from backend.app.ai.transit_tools import Transit, TransitResult, TransitRow
from backend.app.schemas.transit_history import HistoryQuery
from backend.app.services import transit_geo, transit_history, transit_live, transit_store
from tests.test_analyst import agent
from tests.test_transit_assistant import commute, sample_rent


async def no_db(operation: Callable) -> None:
    pytest.fail("No 311 lookup expected")


def test_language_is_not_a_rewrite_or_a_tool_argument() -> None:
    assert response_language("What's the commute?", "zh-CN") == "en"
    assert response_language("讲讲通勤。", "en") == "zh-CN"
    assert response_language("请用英文回答。", "zh-CN") == "en"
    assert response_language("Answer in Chinese, please.", "en") == "zh-CN"
    assert response_language("请说说这里的交通", None) == "zh-CN"
    with pytest.raises(ValidationError):
        Ask(language="unsupported", message="Hi")
    brief = Brief(
        question="Find a commute to Union Square",
        language="zh-CN",
        context=Context(),
        objectives=["transit"],
        evidence=[],
    )
    instruction, payload = json.loads(brief.payload("script"))["messages"]
    assert "clarifications in Simplified Chinese" in instruction["content"]
    data = json.loads(payload["content"])
    assert data["question"] == brief.question and "language" not in data


def test_station_history_only_scopes_verified_passenger_stops(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    def query(**kwargs: object) -> dict:
        q = HistoryQuery.model_validate(kwargs)
        assert q.station == "subway:X,subway:Y" and q.day == "weekday"
        return dict(
            first="2025-01-01",
            last="2026-10-31",
            mode="subway",
            citation="5wq4-mkjj",
            edition="test",
            notes=["Transfers included"],
            total=1,
            rows=[
                dict(
                    station="subway:X",
                    stations=["subway:X", "subway:Y"],
                    name="Public terminal",
                    value=12345,
                    transfers=12,
                    days=5,
                    average=2469,
                    lat=40.765432,
                    lon=-73.654321,
                )
            ],
        )

    monkeypatch.setattr(transit_history, "analyze", query)
    monkeypatch.setattr(
        transit_geo, "resolve", lambda *_: dict(name="College", mode="place", id="place:college")
    )
    monkeypatch.setattr(
        transit_geo, "nearby", lambda *_: {"places": [{"id": "subway:X"}, {"id": "subway:Y"}]}
    )
    q = Transit(operation="history", kind="station", origin="College", day="weekday")
    result = transit_context.history(q, "T1", tmp_path, "2026-12-23")
    assert len(result.rows) == 1
    row = result.rows[0]
    assert row.metrics["rides"] == 12345 and row.metrics["transfers"] == 12
    assert "station=subway%3AX" in row.link
    wire = json.dumps(result.public())
    assert "40.765432" not in wire and "73.654321" not in wire and "#/explore" not in wire
    with pytest.raises(InvalidAction):
        transit_context.history(
            q.model_copy(update={"kind": "reliability"}), "T2", tmp_path, "2026-12-23"
        )


def test_matched_month_change_and_otp_unit_slots(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    def query(**kwargs: object) -> dict:
        q = HistoryQuery.model_validate(kwargs)
        data = dict(
            first="2025-01-01",
            last="2026-10-01",
            mode="subway",
            citation="reviewed",
            edition="test",
            notes=[],
            total=2,
        )
        if q.kind == "yoy":
            return dict(
                **data,
                summary=dict(value=330, prior=300, change_pct=10, months=2),
                rows=[
                    dict(date="2026-02-01", value=200, prior=200, change_pct=0),
                    dict(date="2026-01-01", value=130, prior=100, change_pct=30),
                ],
            )
        assert q.indicator == "otp" and q.period is None and q.route == "7"
        if q.limit != 1:
            assert str(q.start) == "2025-11-01"
        return dict(**data, rows=[dict(date="2026-10-01", route="7", value=83.25)])

    monkeypatch.setattr(transit_history, "analyze", query)
    yoy = transit_context.history(
        Transit(operation="history", kind="yoy"), "T1", tmp_path, "2026-12-23"
    )
    assert yoy.rows[0].metrics["months"] == 2 and yoy.rows[0].metrics["change_pct"] == 10
    otp = transit_context.history(
        Transit(operation="history", kind="reliability", route="7", metric="otp", months=12),
        "T2",
        tmp_path,
        "2026-12-23",
    )
    text, refs = study_text(
        "[T1.1.change_pct] · 7号线终点准点率 [T2.1.otp_pct]%", [], transit=[yoy, otp]
    )
    assert text == "10% · 7号线终点准点率 83.25%" and len(refs) == 2
    with pytest.raises(InvalidAction):
        study_text("[T1.1.rides]%", [], transit=[yoy])


def test_live_projection_masks_untrusted_text_and_excludes_stale(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    stamp = "2026-12-23T13:00:00+00:00"
    data = dict(
        checked_at=stamp,
        feeds=[
            dict(id="line", kind="trips", state="current", feed_time=stamp),
            dict(id="alerts", kind="alerts", state="current", feed_time=stamp),
        ],
        alerts=[dict(feed="alerts", title="untrusted alert text", routes=["7"], effect="DETOUR")],
        cancellations=[],
        outages=[],
        arrivals=[
            dict(
                feed="line",
                trip_id="raw-trip",
                route="7",
                direction="N",
                track="raw-track",
                arrival="2026-12-23T13:12:00+00:00",
                departure=None,
            )
        ],
    )
    monkeypatch.setattr(transit_live, "live", lambda **_: data)
    monkeypatch.setattr(
        transit_geo, "resolve", lambda *_: dict(name="Terminus", mode="subway", id="subway:X")
    )
    q = Transit(operation="live", station="Terminus")
    result = transit_context.live(q, "T1", tmp_path)
    wire = json.dumps(result.public())
    assert all(v not in wire for v in ["untrusted", "raw-trip", "raw-track"]) and "DETOUR" in wire
    text, refs = study_text("Next 7 train: [T1.1.arrival].", [], transit=[result])
    assert text == "Next 7 train: 08:12:00." and refs == ["T1.1.arrival"]
    with pytest.raises(InvalidAction):
        study_text("Next 7 train at 08:13.", [], transit=[result])
    for feed in data["feeds"]:
        feed["state"] = "stale"
    assert not transit_context.live(q, "T2", tmp_path).rows


@pytest.mark.anyio
async def test_revision_holds_constraints_and_local_summary_across_service_check(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def analyze(q: Transit, eid: str, _: dict) -> TransitResult:
        if q.operation == "compare":
            return commute(q, eid, {})
        if q.operation == "live":
            row = TransitRow(label="A", routes=["A"], category="alerts", metrics={"alerts": 0})
        else:
            row = TransitRow(label="2026-10-01", routes=["A"], metrics={"cjtp_pct": 84.5})
        return TransitResult(
            id=eid, query=q, note="fixture", edition="test", date="2026-10-01", rows=[row]
        )

    monkeypatch.setattr(transit_tools, "analyze", analyze)
    monkeypatch.setattr(
        transit_tools,
        "reliability_actions",
        lambda _: [Transit(operation="history", kind="reliability", route="A")],
    )
    monkeypatch.setattr(rentals, "analyze", sample_rent)
    goals = ["transit", "rentals"]
    first_action = dict(
        operation="compare",
        destination="Campus",
        modes=["subway"],
        limit_min=37,
        max_transfers=1,
        preference="fewer_transfers",
        reliability=True,
    )
    answer = dict(
        goals=goals, sources=["T1", "T2", "R1"], answer="Check the entrance before signing."
    )
    planner = agent(
        dict(
            goals=goals,
            transit=[first_action],
            rentals=[dict(budget=2000, bedrooms=[0], visuals=[])],
        ),
        answer,
        dict(goals=["transit"], transit=[dict(operation="live", route="A")]),
        dict(goals=["transit"], sources=["T1"], answer="Check the time of the update."),
        dict(
            goals=goals,
            purpose="revise",
            transit=[dict(operation="compare", destination="Other campus")],
        ),
        answer,
    )
    session = {"session_id": "abc", "conversation_id": "def"}
    initial = await planner.run(
        Ask(
            message="My budget is $2,000. Compare 37-minute commutes and reliability.",
            language="en",
        ),
        no_db,
        **session,
    )
    assert "$1,857" in initial.answer and "84.5%" in initial.answer
    live = await planner.run(
        Ask(message="Any service changes for the A?", parent=initial.parent), no_db, **session
    )
    revised = await planner.run(
        Ask(message="Change the destination to another campus.", parent=live.parent),
        no_db,
        **session,
    )
    q = revised.transit[0].query
    assert (q.destination, q.limit_min, q.modes, q.max_transfers, q.reliability) == (
        "Other campus",
        37,
        ["subway"],
        1,
        True,
    )
    assert revised.rentals[0].query.budget == 2000
    for brief in planner.provider.seen:
        projection = json.loads(brief.payload("test"))["messages"][1]["content"]
        assert all(
            token not in projection
            for token in ["1857", "Restricted market name", "-143", "sensitive-provider-id"]
        )


@pytest.mark.anyio
async def test_clarifying_after_search_preserves_both_limits(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(transit_tools, "analyze", commute)
    monkeypatch.setattr(rentals, "analyze", sample_rent)
    goals = ["transit", "rentals"]
    action = dict(operation="compare", destination="Campus", limit_min=37, max_transfers=1)
    planner = agent(
        dict(goals=goals, transit=[action], rentals=[dict(budget=2000, bedrooms=[0])]),
        dict(goals=goals, sources=["T1", "R1"], answer="先核对入口。"),
        dict(goals=goals, transit=[dict(operation="search", origin="University")]),
        dict(goals=goals, answer="请选择校区。", clarify={"slot": "area"}),
    )
    session = {"session_id": "a", "conversation_id": "b"}
    initial = await planner.run(Ask(message="租房预算2000美元，通勤37分钟内。"), no_db, **session)
    clarification = await planner.run(
        Ask(
            message="保持2000美元预算和37分钟通勤限制，换到另一所大学附近看房。",
            parent=initial.parent,
        ),
        no_db,
        **session,
    )
    assert clarification.status == "clarify"
    memory = planner.memory.get(clarification.parent, "a", "b")
    assert memory.context.pending.slot == "area"
    assert memory.context.previous_rentals[0].budget == 2000
    compare = next(t for t in memory.context.previous_transit if t.operation == "compare")
    assert compare.limit_min == 37 and compare.max_transfers == 1


def test_clock_and_verified_literals_do_not_mask_false_durations() -> None:
    item = commute(Transit(operation="compare", limit_min=37), "T1", {})
    assert study_text("筛选通勤不超过37分钟的地点。", [], transit=[item])[0]
    with pytest.raises(InvalidAction):
        study_text("Median 37 minutes.", [], transit=[item])
    item.query = Transit(operation="nearby")
    item.rows[0].metrics = {"distance_m": 125}
    assert study_text("125 meters.", [], transit=[item])[1] == ["T1.1.distance_m"]
    with pytest.raises(InvalidAction):
        study_text("125 minutes.", [], transit=[item])


def test_agent_probes_only_selected_sources(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setattr(
        transit_store, "accepted", lambda: (tmp_path, {"status": {"default_date": "2026-12-23"}})
    )
    with pytest.raises(InvalidAction):
        transit_tools.analyze(
            Transit(operation="history", kind="profile", station="Central", origin="Campus"),
            "T1",
            {},
        )
    with pytest.raises(InvalidAction):
        transit_tools.analyze(Transit(operation="live", route="7", date="2026-09-10"), "T1", {})


def test_station_dimension_and_service_date_do_not_authorize_measures() -> None:
    item = commute(Transit(operation="history", kind="station", origin="Campus"), "T1", {})
    item.rows = [
        TransitRow(label="Parkway (90 St) (4,5)", stop_id="subway:X", metrics={"rides": 1200})
    ]
    for name in ("Parkway (90 St)", "Parkway（90 St）（4,5）"):
        assert study_text(f"{name}: [T1.1.rides]", [], transit=[item])[1] == ["T1.1.rides"]
    for text in (
        "Parkway (90 St) (3)",
        "90 rides",
        "4 minutes",
        "2026-12-17",
        "2026 minutes",
        "311 rides",
    ):
        with pytest.raises(InvalidAction):
            study_text(text, [], transit=[item])
    assert study_text("2026年12月16日", [], transit=[item])[0]
    scheduled = commute(Transit(operation="compare", limit_min=37), "T1", {})
    assert study_text("37-minute cap, median 22 minutes", [], transit=[scheduled])[1] == [
        "T1.1.median"
    ]
    with pytest.raises(InvalidAction):
        study_text("Median 26 minutes.", [], transit=[scheduled])


def test_live_clock_evidence_is_role_and_direction_specific() -> None:
    item = commute(Transit(operation="live", station="Station"), "T1", {})
    item.date = "2026-12-16T08:01:02-05:00"
    item.rows = [
        TransitRow(
            label="Station",
            routes=["4"],
            direction="S",
            arrival="2026-12-16T08:04:05-05:00",
            feed_time="2026-12-16T08:00:21-05:00",
        )
    ]
    assert study_text("往南的4号线预计8:04到达（发布时间08:00:21）。", [], transit=[item])[0]
    for text in (
        "Northbound arrival 08:04",
        "5 train arrives at 08:04",
        "Arrives 08:00:21",
        "Northbound [T1.1.arrival]",
        "乘坐4分钟",
        "Arrival 08:01:02",
    ):
        with pytest.raises(InvalidAction):
            study_text(text, [], transit=[item])
    draft, _ = review_studies(
        Decision(goals=["transit"], answer="Check again later.", sources=["T1"]),
        Trace(run_id="test", model="script", objectives=["transit"]),
        [],
        [],
        False,
        False,
        transit=[item],
        question="Next northbound train?",
    )
    assert draft.status == "partial" and draft.execution.unanswered == ["transit"]


def test_restore_only_uncited_verified_series_and_retain_partial() -> None:
    item = commute(Transit(operation="history", kind="reliability", route="5"), "T1", {})
    item.checked = 2
    item.rows = [
        TransitRow(label=f"2026-0{i}-01", routes=["5"], metrics={"cjtp_pct": v})
        for i, v in enumerate([85, 90], 1)
    ]
    reply = Reply(
        status="partial",
        answer="Allow spare time.",
        transit=[item],
        execution=Trace(run_id="test", model="script", removed_claims=1),
    )
    restore_transit_findings(reply, False)
    assert (
        "85.00%" in reply.answer
        and "90.00%" in reply.answer
        and reply.answer.endswith("Allow spare time.")
    )
    assert reply.status == "partial" and reply.study_references == [
        "T1.1.cjtp_pct",
        "T1.2.cjtp_pct",
    ]
    item.rows[0].routes = ["4"]
    reply.study_references.clear()
    restore_transit_findings(reply, False)
    assert not reply.study_references


def test_local_shortlist_respects_transfer_preference_before_speed() -> None:
    item = commute(Transit(operation="compare", preference="fewer_transfers"), "T1", {})
    result = sample_rent(rentals.Rental(budget=2000), "R1", [item.rows[0].area])
    item.rows.append(
        item.rows[0].model_copy(
            update={"label": "Direct", "metrics": {"median": 27, "transfers": 0}}
        )
    )
    result.rows.append(
        result.rows[0].model_copy(update={"place": "Direct", "region_id": "test", "label": "Other"})
    )
    reply = Reply(
        status="success", answer="", transit=[item], execution=Trace(run_id="test", model="script")
    )
    _, refs = rental_text.commute_options(reply, result, False)
    assert refs[1] == "T1.2.median"
    item.query.preference = "fastest"
    _, refs = rental_text.commute_options(reply, result, False)
    assert refs[1] == "T1.1.median"


@pytest.mark.anyio
async def test_requested_district_context_reruns_for_retargeted_commute(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    seen = []

    def analyze(q: housing.Housing, eid: str, totals: object) -> housing.HousingResult:
        seen.append(q)
        return housing.HousingResult(
            id=eid,
            query=q,
            edition_sha256="test",
            observed_at="test",
            rows=[
                housing.HousingRow(
                    label="district",
                    borough="BROOKLYN",
                    district=302,
                    group=None,
                    metrics={"violations": 3},
                )
            ],
        )

    monkeypatch.setattr(transit_tools, "analyze", commute)
    monkeypatch.setattr(housing, "analyze", analyze)
    goals = ["transit", "housing"]
    answer = dict(goals=goals, sources=["T1", "H1"], answer="Inspect the building.")
    planner = agent(
        dict(
            goals=goals,
            transit=[dict(operation="compare", destination="A")],
            housing=[dict(group_by=["district"], conditions=["heat"])],
        ),
        answer,
        dict(goals=goals, transit=[dict(previous=1, destination="B")]),
        answer,
    )
    session = {"session_id": "a", "conversation_id": "b"}
    initial = await planner.run(
        Ask(message="Compare commute and heating violations."), no_db, **session
    )
    revised = await planner.run(
        Ask(message="Change destination and keep the same criteria.", parent=initial.parent),
        no_db,
        **session,
    )
    assert revised.housing and len(seen) == 2
    assert seen[1].districts == [302] and seen[1].conditions == ["heat"]
