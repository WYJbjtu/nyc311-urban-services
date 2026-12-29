"""Behavioral checks on branch-local selectors and immutable schedule reuse."""

import json
from pathlib import Path

import pytest

from backend.app.ai import candidate_plans, transit_tools
from backend.app.ai.area_comparison import Criteria
from backend.app.ai.decision_checks import bind_limits
from backend.app.ai.decisions import Ask, Brief, Context, Trace
from backend.app.ai.investigations import Investigation, route
from backend.app.ai.meaning import Objective
from backend.app.ai.semantic import InvalidAction, Query
from backend.app.ai.transit_tools import Transit
from backend.app.services import transit_store
from tests.test_analyst import agent
from tests.test_analyst import synthetic as synthetic
from tests.test_phase4a_investigations import raw
from tests.test_transit_assistant import commute


def comparison() -> Transit:
    return Transit(
        operation="compare",
        destination="North Pavilion",
        date="2026-05-14",
        max_transfers=0,
        modes=["subway", "bus"],
        limit_min=32,
        criteria=Criteria(
            budget=1750,
            people=3,
            bedrooms=[2],
            noise=True,
            heat=True,
            heat_requests=True,
            order="heat",
        ),
    )


def test_sparse_changes_keep_unrelated_constraints_and_withdraw_only_selected_sources() -> None:
    old = comparison()
    edit = Transit(previous=1, criteria=Criteria(heat=False)).apply([old])
    assert edit.criteria.heat_requests and edit.criteria.order == "time"
    assert bind_limits(edit, "Drop HPD heating violations only", old) == edit
    new = bind_limits(edit, "先不考虑供暖，优先看住宅噪音。", old)
    assert new.criteria == old.criteria.model_copy(
        update={"heat": False, "heat_requests": False, "order": "noise"}
    )
    assert old.criteria.heat and old.criteria.heat_requests
    new = bind_limits(new, "No roommates now.", new)
    assert new.criteria.people == 1 and not new.criteria.solo
    new = bind_limits(new, "和两名室友合租。", new)
    assert new.criteria.people == 3 and new.criteria.budget == 1750
    new = Transit(previous=1, criteria=Criteria(order="budget")).apply([new])
    new = Transit(previous=1, criteria=Criteria(budget=None, bedrooms=[])).apply([new])
    assert new.criteria.budget is None and new.criteria.bedrooms == []
    assert new.criteria.order == "time" and new.criteria.rent and new.criteria.noise
    new = Transit(previous=1, criteria=Criteria(rent=False)).apply([new])
    assert not new.criteria.rent and new.criteria.noise
    assert candidate_plans.schedule_key(old) == candidate_plans.schedule_key(new)


def test_restatement_cannot_reactivate_withdrawn_criteria_or_change_budget_unit() -> None:
    old = comparison()
    old.criteria.heat_requests = False
    old.criteria.budget_basis = "household"
    request = "去掉供暖这个偏好，其他都不改，先看住宅噪音。"
    sparse = Transit(previous=1, criteria=Criteria(heat=False)).apply([old])
    corrected = bind_limits(sparse, request, old)
    assert not corrected.criteria.heat and corrected.criteria.order == "noise"
    assert bind_limits(old, request, None) == corrected
    assert bind_limits(old, "不要去掉供暖。", old) == old
    assert bind_limits(old, "Don't remove heating.", old) == old
    assert bind_limits(old, "个人预算1750美元。", None).criteria.budget_basis == "person"
    assert old.criteria.budget_basis == "household" and old.criteria.heat


@pytest.mark.parametrize("message", ["去掉布鲁克林。", "Remove Brooklyn."])
def test_remove_from_named_region_comparison_keeps_period_and_category(message: str) -> None:
    query = Query(
        start="2025-02-01",
        end_inclusive="2025-02-28",
        boroughs=["QUEENS", "BROOKLYN", "BRONX"],
        categories=["Rodent"],
    )
    context = Context(active=1)
    old = Investigation(1, Objective(), query, context, (), (), "success")
    selected = route(message, (old,), context, Trace(model="script", run_id="test"))
    assert selected.objective.boroughs == ["QUEENS", "BRONX"]
    assert selected.objective.period.start == query.start
    assert selected.objective.categories == query.categories


def test_schedule_compatibility_and_canonical_patch() -> None:
    old = comparison()
    key = candidate_plans.schedule_key(old)
    for change in [
        {"destination": "South Pavilion"},
        {"max_transfers": 1},
        {"modes": ["bus"]},
        {"modes": []},
        {"time": "09:10"},
        {"walk_m": 500},
        {"day": "sunday"},
        {"date": "2026-05-15"},
        {"districts": [301]},
        {"origins": ["A"]},
    ]:
        assert candidate_plans.schedule_key(Transit(previous=1, **change).apply([old])) != key
    edit = Transit(previous=1, day="sunday").apply([old])
    assert edit.date is None and edit.typical and edit.max_transfers == 0
    edit = Transit(previous=1, date=old.date, modes=["bus", "subway"]).apply([edit])
    assert not edit.day and not edit.typical
    cleared = Transit(previous=1, date=None).apply([edit])
    assert cleared.date is None and cleared.typical is None
    pending = Transit(operation="compare", mode="bus")
    assert Transit(previous=1, modes=["subway"]).apply([pending]).mode is None
    assert (
        candidate_plans.schedule_key(
            Transit(previous=1, modes=["bus", "subway"], limit_min=20).apply([old])
        )
        == key
    )


def test_add_remove_and_readd_explicit_candidates() -> None:
    initial = Transit(operation="compare", origins=["A", "B"])
    added = Transit(previous=1, add_origins=["C", "c", "A"]).apply([initial])
    assert [name.casefold() for name in added.add_origins] == ["c"]
    revised = Transit(previous=1, remove_origins=["C", "B"]).apply([added])
    assert revised.remove_origins == ["B"] and not revised.add_origins
    restored = Transit(previous=1, add_origins=["b"]).apply([revised])
    assert restored == initial
    with pytest.raises(InvalidAction):
        Transit(previous=1, add_origins=["C"], remove_origins=["c"]).apply([initial])


def test_relimit_uses_all_three_samples_and_never_mutates_parent(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    q = comparison()
    plan = {**raw(), "limit_min": q.limit_min, "note": "synthetic"}
    plan["rows"][0].update(samples=[12, 12, 15.02], max=15.02)
    edition = {"edition": plan["edition"], "default_date": plan["date"]}
    monkeypatch.setattr(transit_store, "accepted", lambda: (Path(), {"status": edition}))
    scans = []

    def scan(root: Path, request: Transit, options: dict) -> dict:
        scans.append(request)
        return {**plan, "edition": edition["edition"]}

    monkeypatch.setattr(candidate_plans, "discover", scan)
    edit = Transit(previous=1, limit_min=15).apply([q])
    card = transit_tools.analyze(edit, "T1", {}, reuse=plan)
    assert not card.rows[0].within and card.plan["limit_min"] == 15
    assert not scans and plan["rows"][0]["within"] and plan["limit_min"] == 32
    assert candidate_plans.relimit(card.plan, q)["rows"][0]["within"]
    plan["rows"][0].update(samples=[12, 15, 15])
    assert candidate_plans.relimit(plan, edit)["rows"][0]["within"]
    plan["rows"][0].update(samples=[12, None, 14])
    assert not candidate_plans.relimit(plan, edit)["rows"][0]["within"]
    edition["edition"] = "replacement"
    transit_tools.analyze(q, "T1", {}, reuse=plan)
    assert scans == [q]


def test_archived_map_flag_does_not_return_to_model_or_control_plan() -> None:
    q = Transit(operation="compare", criteria=Criteria(map=True, noise=True))
    context = Context(previous_transit=[q], schedule=(q, raw()))
    brief = Brief(question="Show the comparison", context=context, evidence=[], objectives=[])
    messages = json.loads(brief.payload("offline"))["messages"]
    data = json.loads(messages[1]["content"])
    assert data["context"]["previous_transit"][0]["criteria"] == {"noise": True}
    assert "schedule" not in data["context"]
    assert "map links" not in messages[0]["content"]


@pytest.mark.anyio
async def test_resume_selected_typed_branch_not_latest_destination(
    monkeypatch: pytest.MonkeyPatch,
    synthetic: object,
) -> None:
    monkeypatch.setattr(transit_tools, "analyze", commute)
    answer = dict(goals=["transit"], sources=["T1"], answer="Check the scheduled trips.")
    steps = []
    for query in [
        dict(operation="compare", destination="North Pavilion", limit_min=27, max_transfers=0),
        dict(operation="compare", destination="South Pavilion", limit_min=50, max_transfers=2),
        dict(previous=1, time="09:10"),
    ]:
        steps.extend([dict(goals=["transit"], transit=[query]), answer])
    analyst = agent(*steps)
    session = {"session_id": "one", "conversation_id": "branch"}
    first = await analyst.run(Ask(message="Commute to North Pavilion."), synthetic, **session)
    second = await analyst.run(
        Ask(message="New topic: commute to South Pavilion.", parent=first.parent),
        synthetic,
        **session,
    )
    assert not analyst.provider.seen[2].context.previous_transit
    resumed = await analyst.run(
        Ask(
            message="Back to the North Pavilion commute, change the departure to 09:10.",
            parent=second.parent,
        ),
        synthetic,
        **session,
    )
    q = resumed.transit[0].query
    assert (q.destination, q.limit_min, q.max_transfers, q.time) == (
        "North Pavilion",
        27,
        0,
        "09:10",
    )
    assert resumed.execution.recalled == [first.execution.investigation]
    assert len(analyst.memory.entries[resumed.parent].archive) == 2
