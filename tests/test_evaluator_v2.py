"""Adversarial evaluator fixtures. No live service, model or grader under test as oracle."""

import json

import pytest

from backend.app.ai.answers import render
from backend.app.ai.contracts import (
    Analysis,
    Answer,
    Coverage,
    Dates,
    Evidence,
    Execution,
    Pending,
    Place,
    Provenance,
    Question,
    Result,
    Scope,
)
from backend.app.ai.fake import Deterministic
from backend.app.ai.provider import Call
from backend.app.ai.registry import resolve_area
from backend.app.schemas.atlas import Group, Stats
from evaluation.ai.oracle import VERSION
from evaluation.ai.v2 import Observer, assess

OCT = {"start": "2025-10-01", "end_inclusive": "2025-10-31"}
Q = Question(message="Count requests in Brooklyn in October 2025")
SPEC = {"tool": "get_area_summary", "dates": list(OCT.values()), "borough": "BROOKLYN"}
WANT = {
    "scope": Scope(**OCT, borough="BROOKLYN").model_dump(),
    "coverage": "complete",
    "stats": {"count": 4},
    "items": [["A", 4]],
}


def summary(borough: str = "BROOKLYN", count: int = 4, index: int = 1) -> Evidence:
    stats = Stats(
        count=count,
        closed=count,
        eligible=count,
        other_status=0,
        missing_close=0,
        negative=0,
        over_year=0,
        hours=3,
        closed_percent=100,
    )
    return Evidence(
        query_id=f"run:Q{index}",
        call_id=f"id{index}",
        scope=Scope(**OCT, borough=borough),
        provenance=Provenance(edition=VERSION),
        tool_name="get_area_summary",
        status="success",
        coverage=Coverage(status="complete", complete_months=[OCT["start"]], partial_months=[]),
        data=Result(stats=stats, items=[Group(label="A", count=count)]),
    )


def answer(*items: Evidence, status: str = "success") -> Answer:
    return render(Q, list(items), Execution(run_id="a" * 32, model="test"), status)


def observe(*items: Evidence) -> Observer:
    obs = Observer(Deterministic())
    for item in items:
        args = item.scope.model_dump(exclude_none=True) if item.scope else {"name": "Brooklyn"}
        obs.calls[item.batch, item.call_id] = Call(
            id=item.call_id, name=item.tool_name, arguments=args
        )
    return obs


@pytest.mark.parametrize("reverse", [True, False])
def test_parallel_resolvers_linked_by_identity_target_and_scope(reverse: bool) -> None:
    area = Evidence(
        query_id="run:Q1",
        call_id="area",
        tool_name="resolve_area",
        status="success",
        data=Result(areas=resolve_area("Brooklyn")),
    )
    noise = Evidence(
        query_id="run:Q2",
        call_id="sensitiveid",
        tool_name="resolve_problem",
        status="ambiguous_problem",
        data=Result(labels=["Noise - Park", "Noise"]),
    )
    other = Evidence(
        query_id="run:Q3",
        call_id="other",
        tool_name="resolve_problem",
        status="success",
        data=Result(labels=["Other"]),
    )
    items = [area, noise, other]
    if reverse:
        items.reverse()
    obs = observe(*items)
    obs.calls[1, "sensitiveid"].arguments = {"name": "NOISE"}
    obs.calls[1, "other"].arguments = {"name": "Other"}
    ans = answer(*items, status="ambiguous_problem")
    ans.pending = Pending(
        needs="problem",
        draft=Analysis(places=(Place(borough="BROOKLYN"),), dates=Dates(**OCT), metric="summary"),
        options=["Noise", "Noise - Park"],
    )
    spec = {"status": "ambiguous_problem", "tool": "resolve_problem", "name": "noise"}

    def grade() -> dict:
        return assess("noise", Q, ans, spec, [{"labels": ["Noise", "Noise - Park"]}], obs)

    row = grade()
    assert row["pass"] and row["ambiguity"] and "sensitiveid" not in json.dumps(row)
    obs.calls[1, "sensitiveid"].arguments = {"name": "Other"}
    assert not grade()["pass"]
    obs.calls[1, "sensitiveid"].arguments = {"name": "Noise"}
    noise.batch = 2
    assert not grade()["pass"]
    noise.batch = 1
    ans.pending.draft.places = (Place(borough="QUEENS"),)
    assert not grade()["pass"]
    ans.pending.draft.places = (Place(borough="BROOKLYN"),)
    noise.data.labels = ["Noise"]
    assert not grade()["pass"]


def test_area_candidates_not_last_row() -> None:
    area = Evidence(
        query_id="run:Q1",
        call_id="a",
        tool_name="resolve_area",
        status="ambiguous_area",
        data=Result(areas=resolve_area("CD 2")),
    )
    other = Evidence(
        query_id="run:Q2",
        call_id="b",
        tool_name="resolve_area",
        status="success",
        data=Result(areas=resolve_area("NYC")),
    )
    obs = observe(area, other)
    obs.calls[1, "a"].arguments = {"name": "Community Board 2"}
    spec = {
        "tool": "resolve_area",
        "status": "ambiguous_area",
        "name": "District 2",
        "candidates": ["102", "202", "302", "402", "502"],
    }
    ans = answer(area, other, status="ambiguous_area")
    assert assess("case", Q, ans, spec, [], obs)["pass"]
    area.data.areas.pop()
    assert not assess("case", Q, ans, spec, [], obs)["pass"]


def test_scope_and_numerical_are_independent() -> None:
    wrong_area = summary("QUEENS")
    grade = assess("wrong", Q, answer(wrong_area), SPEC, [WANT], observe(wrong_area))
    assert grade["numerical"] and not grade["geography"] and not grade["pass"]
    wrong_value = summary(count=7)
    grade = assess("wrong", Q, answer(wrong_value), SPEC, [WANT], observe(wrong_value))
    assert grade["scope"] and not grade["numerical"] and not grade["pass"]
    fact = summary()
    ans = answer(fact)
    ans.answer += " There were 500 more."
    assert not assess("extra", Q, ans, SPEC, [WANT], observe(fact))["grounding"]


def test_alternate_equivalent_path_and_atomic_comparison() -> None:
    a, b = summary(), summary("BRONX", index=2)
    spec = {**SPEC, "tool": "get_grouped_statistics", "dimension": "problems", "limit": 1}
    truth = {k: v for k, v in WANT.items() if k != "stats"}
    assert assess("top", Q, answer(a), spec, [truth], observe(a))["pass"]
    spec = {**SPEC, "compare": ["BROOKLYN", "BRONX"]}
    pair = [WANT, {**WANT, "scope": b.scope.model_dump()}]
    assert assess("pair", Q, answer(b, a), spec, pair, observe(a, b))["pass"]
    b.batch = 2
    assert not assess("pair", Q, answer(b, a), spec, pair, observe(a, b))["pass"]


def test_refusals_missing_parent_and_wrong_coverage() -> None:
    obs = observe()
    refused = answer(status="unsupported")
    assert assess("outside", Q, refused, {"status": "unsupported"}, [], obs)["pass"]
    grade = assess("orphan", Q, refused, SPEC, [WANT], obs, followup=True, parent_failed=True)
    assert grade["parent_failed"] and not grade["inheritance"] and not grade["numerical"]
    item = summary()
    item.coverage.status = "partial"
    assert not assess("partial", Q, answer(item), SPEC, [WANT], observe(item))["pass"]
    assert not assess(
        "leak", Q, answer(item, status="unsupported"), {"status": "unsupported"}, [], obs
    )["pass"]
    refused.answer += " There were 166 requests."
    assert not assess("leak", Q, refused, {"status": "unsupported"}, [], obs)["grounding"]


def test_reject_missing_bindings_and_partial_scope_drift() -> None:
    fact = summary()
    ans = answer(fact)
    assert not assess("orphan", Q, ans, SPEC, [WANT], observe())["binding"]
    obs = observe(fact)
    obs.calls[1, "id1"].arguments.pop("borough")
    grade = assess("filled", Q, ans, SPEC, [WANT], obs)
    assert grade["pass"] and grade["parameters"] and not grade["exact_arguments"]
    fact.scope.start = "2025-10-03"
    fact.scope.category_label = "Changed"
    grade = assess("drift", Q, answer(fact), SPEC, [WANT], obs)
    assert not grade["temporal"] and not grade["category"] and not grade["pass"]
    assert grade["numerical"]


def test_rank_limit_is_not_equivalent_even_when_fewer_groups_observed() -> None:
    fact = summary()
    fact.tool_name = "get_grouped_statistics"
    fact.data = Result(items=[Group(label="A", count=4)], dimension="agencies", limit=2)
    spec = {**SPEC, "tool": "get_grouped_statistics", "dimension": "agencies", "limit": 3}
    numerical = {k: v for k, v in WANT.items() if k != "stats"}
    result = assess("rank", Q, answer(fact), spec, [numerical], observe(fact))
    assert not result["pass"] and not result["metric"] and result["numerical"]
