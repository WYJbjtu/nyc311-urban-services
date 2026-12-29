"""Positive and negative typed/serialized clarification checks, no inference."""

from copy import deepcopy

import pytest

from backend.app.ai.boundary import pending_signature
from backend.app.ai.contracts import Analysis, Pending, Question
from backend.app.ai.fake import Deterministic
from backend.app.ai.orchestrator import ToolCallingStrategy
from evaluation.ai import recovery_v2, v2_2
from tests.test_ai import forbidden

DRAFT = {
    "places": [{"borough": "BRONX", "district": 205}],
    "dates": {"start": "2025-04-01", "end_inclusive": "2025-04-30"},
    "category_label": None,
    "metric": "ranking",
    "limit": 4,
    "dimension": "agencies",
}


def test_only_equivalent_container_representations_match() -> None:
    typed = Analysis.model_validate(DRAFT)
    for draft in (typed, typed.model_dump(), typed.model_dump(mode="json")):
        assert v2_2.draft_matches(draft, DRAFT)
    empty = {**DRAFT, "places": []}
    assert v2_2.draft_matches({**empty, "places": ()}, empty)
    pair = {
        **DRAFT,
        "metric": "summary",
        "limit": None,
        "dimension": None,
        "places": DRAFT["places"] + [{"borough": "QUEENS", "district": None}],
    }
    assert not v2_2.draft_matches({**pair, "places": pair["places"][::-1]}, pair)


@pytest.mark.parametrize("field", list(DRAFT))
def test_absent_is_not_explicit_null(field: str) -> None:
    assert not v2_2.draft_matches({k: v for k, v in DRAFT.items() if k != field}, DRAFT)


@pytest.mark.parametrize(
    "change",
    [
        {"places": [{"borough": "BRONX", "district": 202}]},
        {"places": [{"borough": "QUEENS", "district": 205}]},
        {"places": [{"borough": "BRONX"}]},
        {"places": "BRONX"},
        {"dates": {"start": "2025-04-02", "end_inclusive": "2025-04-30"}},
        {"category_label": "Noise"},
        {"dimension": "problems"},
        {"other": 2},
        {"limit": True},
        {"limit": 4.0},
        {"limit": "4"},
    ],
)
def test_different_or_invalid_scope(change: dict) -> None:
    assert not v2_2.draft_matches({**DRAFT, **change}, DRAFT)


def test_resolver_candidates_and_pending_options_are_independent() -> None:
    labels = ["Noise", "Noise - Park"]
    truth = [{"labels": labels}]
    spec = {"pending": "problem", "draft": DRAFT, "status": "ambiguous_problem"}
    hit = {"target_match": True, "status": spec["status"], "data": {"labels": labels}}
    row = {
        "case": "synthetic",
        "group": "new",
        "draft": DRAFT,
        "pending": "problem",
        "audit": [hit],
        "v2_0": {"passed": True},
        "pass": False,
        "failures": ["draft_match"],
    }
    original = deepcopy(row)
    pending = {"options": labels[::-1], "board": None}
    assert all(v2_2.draft_checks(row, spec, truth, pending).values())
    for bad in ([], labels[:1], ["Noise"] * 2, labels + ["Extra"], ["noise", "Noise - Park"]):
        checks = v2_2.draft_checks(row, spec, truth, {**pending, "options": bad})
        assert not checks["options"] and checks["candidates"]
    result = v2_2.retained(row, spec, truth)
    assert result["retained_pass"] and result["full_pass"] is None
    assert result["not_retained"] == ["board", "options"] and row == original
    broken = deepcopy(row)
    broken["audit"][0]["data"]["labels"].pop()
    assert not v2_2.retained(broken, spec, truth)["retained_pass"]
    assert not v2_2.retained({**row, "failures": ["draft_match", "grounding"]}, spec, truth)[
        "retained_pass"
    ]


@pytest.mark.anyio
async def test_full_typed_clarification_and_wrong_board_or_candidates() -> None:
    q = Question(message="How many requests in District 5 in April 2025?")
    spec = {
        "tool": "resolve_area",
        "name": "District 5",
        "candidates": ["105", "205", "305", "405"],
        "status": "ambiguous_area",
        "pending": "area",
        "board": 5,
        "draft": {
            "places": [],
            "metric": "summary",
            "category_label": None,
            "dates": DRAFT["dates"],
        },
    }
    observer = recovery_v2.Observer(Deterministic())
    a = await ToolCallingStrategy(observer).run(q, forbidden)
    assert a.pending and a.pending.board == 5
    frozen = recovery_v2.assess("synthetic", q, a, spec, [], observer)
    assert frozen["failures"] == ["draft_match"] and frozen["v2_0"]["passed"]
    fixed = v2_2.assess("synthetic", q, a, spec, [], observer)
    assert fixed["pass"] and all(fixed["draft_checks"].values())
    a.pending = Pending(needs="area", draft=a.pending.draft, board=4)
    a.pending.proof = pending_signature(a.pending, [])
    wrong = v2_2.assess("synthetic", q, a, spec, [], observer)
    assert not wrong["pass"] and not wrong["draft_checks"]["board"]
    a.evidence[0].data.areas.pop()
    assert not v2_2.assess("synthetic", q, a, spec, [], observer)["draft_checks"]["candidates"]
