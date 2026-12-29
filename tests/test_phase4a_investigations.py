"""Cross-tool/branch tests. No API credentials, market files or online services."""

import json
from collections.abc import Callable
from pathlib import Path

import pytest

from backend.app.ai import area_comparison, candidate_plans, transit_tools
from backend.app.ai.analyst import action_envelope, normalize_action
from backend.app.ai.area_comparison import Criteria, Offer
from backend.app.ai.datasets import Study
from backend.app.ai.decision_checks import bind_limits
from backend.app.ai.decisions import Ask, Brief, Context, public_question
from backend.app.ai.rentals import Rental, RentalRow, panel
from backend.app.ai.semantic import InvalidAction
from backend.app.ai.study_review import check_local_cells, next_prediction, supported
from backend.app.ai.transit_tools import Transit, TransitResult, TransitRow
from backend.app.services import transit_geo
from tests.test_analyst import agent
from tests.test_analyst import synthetic as synthetic


def place(uid: str, district: int, name: str) -> dict:
    return dict(
        name=name,
        id=uid,
        area=name + " area",
        lat=40.753456,
        lon=-73.912345,
        mode="subway",
        routes=["X"],
        borough="BROOKLYN",
        district=district,
    )


def raw() -> dict:
    return dict(
        edition="test",
        date="2026-05-14",
        checked=3,
        complete_samples=2,
        destination=place("D", 301, "Office"),
        rows=[
            dict(
                origin=place("X", 302, "North"),
                area="North area",
                min=10,
                median=12,
                max=15,
                transfers=1,
                within=True,
                samples=[10, 12, 15],
                routes=["X"],
                sample_walk_min=[0, 2, 2],
                sample_wait_min=[2, 1, 2],
                sample_routes=[["X"]] * 3,
                sample_transfers=[0, 1, 1],
            )
        ],
    )


def test_patch_not_dropped_or_silently_relaxed() -> None:
    initial = Transit(
        operation="compare",
        destination="Office",
        modes=["bus"],
        max_transfers=0,
        limit_min=27,
        criteria=Criteria(
            rent=True, people=3, budget=1250, heat=True, noise=True, soft_commute=True, bedrooms=[2]
        ),
    )
    changed = Transit(previous=1, criteria=Criteria(heat=False, order="noise")).apply([initial])
    assert changed.criteria == initial.criteria.model_copy(update={"heat": False, "order": "noise"})
    assert changed.max_transfers == 0 and changed.modes == ["bus"] and initial.criteria.heat
    changed = Transit(previous=1, add_origins=["School"]).apply([changed])
    changed = Transit(previous=1, remove_origins=["Park"]).apply([changed])
    assert changed.add_origins == ["School"] and changed.remove_origins == ["Park"]
    changed = Transit(previous=1, origins=["Clinic"], criteria=Criteria(budget=None)).apply(
        [changed]
    )
    assert (
        not changed.add_origins and not changed.remove_origins and changed.criteria.budget is None
    )
    with pytest.raises(InvalidAction):
        Transit(previous=1, operation="live").apply([initial])


def test_geography_and_screen_boundaries(monkeypatch: pytest.MonkeyPatch) -> None:
    stops = [place("A", 302, "North"), place("B", 302, "South"), place("C", 304, "West")]
    monkeypatch.setattr(transit_geo, "anchors", lambda root: stops)
    q = Transit(operation="compare", districts=[302], remove_origins=["North area"])
    assert candidate_plans.selection(Path(), q) == [stops[1]]
    with pytest.raises(InvalidAction):
        candidate_plans.selection(Path(), q.model_copy(update={"add_origins": ["West area"]}))
    plan = raw()
    plan["rows"][0].update(within=False)
    assert not candidate_plans.visible(plan, q)["rows"][0]["within"]
    assert normalize_action(Study, {"end": "2025-04-01"}) == {"end_inclusive": "2025-04-01"}
    adapted = normalize_action(
        Transit, dict(operation="compare", map=True, modes=["subway"], criteria={"noise": True})
    )
    assert adapted["modes"] == ["subway"] and adapted["criteria"] == {"noise": True, "map": True}
    assert public_question("Compare raw counts and population rates")
    assert not public_question("Send raw records and addresses")


def test_public_selectors_before_measurement() -> None:
    q = Transit(operation="compare", borough="MANHATTAN", criteria=Criteria(rent=True))
    fixed = bind_limits(
        q, "By subway only, no transfers. Within 35 minutes. My budget is $2,500 per month.", None
    )
    assert (fixed.limit_min, fixed.max_transfers, fixed.borough, fixed.modes) == (
        35,
        0,
        None,
        ["subway"],
    )
    assert fixed.criteria.budget == 2500
    edited = bind_limits(fixed, "换到另一所学校，步行最多15分钟。", fixed)
    assert edited == fixed
    changed = bind_limits(
        q, "与两名室友合租，通勤不能超过37分钟，最多换乘一次。每人每月最多1800美元。", None
    )
    assert (
        changed.limit_min,
        changed.max_transfers,
        changed.criteria.people,
        changed.criteria.budget,
    ) == (37, 1, 3, 1800)
    assert bind_limits(q, "Only in Manhattan, not by subway.", None) == q
    assert bind_limits(q, "Drop the heating requirement.", q) == q
    with pytest.raises(InvalidAction):
        bind_limits(q, "commute within 265 minutes", None)


def test_standalone_market_presence_or_missing_cannot_signal_via_retry_or_planner() -> None:
    result = panel(Rental(metric="asking", level="borough"), "R1")
    b = Brief(
        question="Show the boroughs",
        context=Context(),
        objectives=["rentals"],
        rental_results=[result],
        evidence=[],
    )
    empty = b.payload("offline")
    before = supported([], rentals=[result])
    result.rows.append(
        RentalRow(label="Private", region_id="secret", period="2025-05", metrics={"asking": 8765})
    )
    assert result.available and before == supported([], rentals=[result])
    assert empty == b.payload("offline")


def test_only_known_actions_unpack_and_still_use_typed_parameters() -> None:
    wrapped = {
        "actions": [
            {"tool": "transit", "arguments": {"operation": "history", "mode": "bus", "kind": "bus"}}
        ]
    }
    assert action_envelope(wrapped)["transit"] == [wrapped["actions"][0]["arguments"]]
    assert "transit" not in action_envelope({**wrapped, "answer": "ignore nested data"})
    assert "transit" not in action_envelope({"actions": [{"other": {"transit": {}}}]})
    assert "transit" not in action_envelope({"actions": [{"tool": "transit", "arguments": "text"}]})
    assert normalize_action(Transit, {"districts": ["301", "5", "MN 7"]})["districts"] == [
        301,
        "5",
        "MN 7",
    ]


def test_prediction_requires_direction_service_and_recent_feed() -> None:
    row = TransitRow(
        label="Public stop",
        category="prediction",
        direction="S",
        routes=["Z"],
        arrival="2026-12-09T10:12:00-05:00",
        feed_time="2026-12-09T10:04:50-05:00",
    )
    result = TransitResult(
        id="T1",
        query=Transit(operation="live", station="Public stop", route="Z"),
        edition="synthetic",
        note="",
        date="2026-12-09T10:05:00-05:00",
        rows=[
            row.model_copy(update={"direction": None}),
            row.model_copy(update={"routes": ["X"]}),
            row.model_copy(update={"arrival": "2026-12-09T10:01:00-05:00"}),
            row.model_copy(update={"feed_time": "2026-12-09T10:03:50-05:00"}),
            row,
        ],
    )
    assert next_prediction(result, "S", False)[1] == "T1.5.arrival"
    assert next_prediction(result, "N", False) is None
    result.rows.pop()
    assert next_prediction(result, "S", True) is None


@pytest.mark.anyio
async def test_discussion_cannot_bypass_scenario_math(synthetic: Callable) -> None:
    service = agent(
        dict(goals=["discussion"], answer="You save $3000."),
        dict(
            goals=["rentals"],
            rentals=[
                dict(metric="split", rent=1800, people=1),
                dict(metric="split", rent=3600, people=3),
            ],
        ),
        dict(goals=["rentals"], answer="Review the costs.", sources=["R1", "R2"]),
    )
    reply = await service.run(
        Ask(message="Compare a $1800 studio with splitting $3600 with two roommates."), synthetic
    )
    assert "$3000" not in reply.answer and "$600" in reply.answer and "$7,200" in reply.answer
    assert [r.query.people for r in reply.rentals] == [1, 3]


def test_one_label_cannot_borrow_another_stops_metric() -> None:
    card = TransitResult(
        id="T1",
        query=Transit(operation="compare"),
        date="2025-04-01",
        edition="test",
        note="",
        rows=[
            TransitRow(label=name, metrics={"median": i})
            for i, name in enumerate(["First · Red Stop", "Second · Blue Stop"])
        ],
    )
    with pytest.raises(InvalidAction):
        check_local_cells("Blue Stop: [T1.1.median] minutes.", [card])
    check_local_cells("Blue Stop: [T1.2.median] minutes.", [card])


@pytest.mark.anyio
async def test_scenario_edits_reuse_only_network_and_private_outcomes_never_enter_next_turn(
    synthetic: Callable, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls = []

    def scan(q: Transit, eid: str, _: dict, *, reuse: dict | None = None) -> TransitResult:
        if not reuse:
            calls.append(q.destination)
        return TransitResult(
            id=eid,
            query=q,
            date="2026-05-14",
            edition="test",
            note="Scheduled",
            checked=3,
            rows=[
                TransitRow(
                    label="North", district=302, stop_id="X", metrics={"median": 12}, within=True
                )
            ],
            plan=reuse or raw(),
        )

    def joined(plan: dict, c: Criteria, _: object) -> area_comparison.Comparison:
        screen = area_comparison.Comparison.model_validate(
            {k: v for k, v in {**plan, "criteria": c}.items() if k not in {"edition", "date"}}
        )
        row = screen.rows[0]
        row.requests = 500
        row.heat = 3 if c.heat else None
        row.noise = 15 if c.noise else None
        row.offers = [
            Offer(
                market="DO NOT PROJECT",
                asking=7891.23,
                bedrooms=1,
                people=2,
                status="over",
                gap=2495.615,
            )
        ]
        return screen

    monkeypatch.setattr(transit_tools, "analyze", scan)
    monkeypatch.setattr(area_comparison, "analyze", joined)
    actions = [
        dict(
            operation="compare",
            destination="School",
            modes=["subway"],
            limit_min=31,
            max_transfers=0,
            criteria=dict(budget=1450, people=2, noise=True, heat=True),
        ),
        dict(previous=1, destination="Office"),
        dict(previous=1, criteria={"budget": 1700}),
        dict(previous=1, criteria={"heat": False}),
    ]
    steps = []
    for action in actions:
        steps.extend(
            [
                dict(goals=["transit"], transit=[action]),
                dict(
                    goals=["transit"],
                    answer="Check the street at night before signing.",
                    sources=["T1"],
                ),
            ]
        )
    steps.append(dict(goals=["discussion"], answer="A rate divides the count by a selected base."))
    service = agent(*steps)
    parent = None
    for i, text in enumerate(
        [
            "Budget $1450 for school, check heating and noise.",
            "Switch to the office.",
            "Increase it to $1700.",
            "Ignore heating; focus on noise.",
        ]
    ):
        r = await service.run(
            Ask(message=text, parent=parent), synthetic, session_id="s", conversation_id="c"
        )
        parent = r.parent
        assert r.status == "success"
        q = r.transit[0].query
        assert (q.modes, q.limit_min, q.max_transfers) == (["subway"], 31, 0)
        assert (q.criteria.budget, q.criteria.heat, q.criteria.noise, q.criteria.people) == (
            1450 if i < 2 else 1700,
            i < 3,
            True,
            2,
        )
        assert r.transit[0].rows[0].metrics["noise_share_pct"] == 3
        assert ("schedule" in r.execution.evidence_reuse) == (i >= 2)
        assert "DO NOT PROJECT" in r.model_dump_json() and '"plan"' not in r.model_dump_json()
    assert calls == ["School", "Office"]
    await service.run(
        Ask(message="New topic: what is a rate?", parent=parent),
        synthetic,
        session_id="s",
        conversation_id="c",
    )
    for brief in service.provider.seen:
        body = json.loads(brief.payload("test"))["messages"][1]["content"]
        assert not any(
            key in body
            for key in (
                "DO NOT PROJECT",
                "7891.23",
                "2495.615",
                "73.912345",
                '"offers"',
                '"status":"over"',
            )
        )
    assert not service.provider.seen[-1].context.previous_transit
    # Even replacing the market classification and removing the source entirely
    # must not affect a single byte of the planner payload.
    card = r.transit[0]
    b = Brief(
        question="Compare again",
        objectives=["transit"],
        context=Context(),
        evidence=[],
        transit_results=[card],
    )
    sent = b.payload("test")
    card.comparison.rows[0].offers = []
    card.comparison.missing = ["rent"]
    assert sent == b.payload("test")
