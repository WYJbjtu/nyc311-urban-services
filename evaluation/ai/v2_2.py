"""scope-v2.2: compare typed drafts at the JSON boundary, not as Python containers."""

from collections.abc import Mapping

from pydantic import ValidationError

from backend.app.ai.contracts import Analysis, Answer, Question
from evaluation.ai import recovery_v2, v2

REVISION = "scope-v2.2"


def draft_matches(actual: Analysis | dict | None, expected: dict) -> bool:
    """Only places can be a tuple or JSON array. Never default a missing expected field."""
    if isinstance(actual, Analysis):
        actual = actual.model_dump()
    if not isinstance(actual, dict) or not expected:
        return False
    if not expected.keys() <= actual.keys():
        return False

    def typed(value: dict) -> Analysis:
        places = value.get("places")
        if not isinstance(places, (list, tuple)) or any(
            not isinstance(p, dict) or p.keys() != {"borough", "district"} for p in places
        ):
            raise ValueError("Incomplete places")
        return Analysis.model_validate({**value, "places": tuple(places)}, strict=True)

    try:
        observed, wanted = typed(actual), typed(expected)
    except (ValueError, ValidationError):
        return False
    # Compare the complete shape, including defaults for unspecified optional fields.
    # Strict validation above rejects e.g. True, 1.0 or "1" for a ranking limit.
    return observed.model_dump(mode="json") == wanted.model_dump(mode="json")


def draft_checks(
    row: dict, spec: dict, truth: list[dict], pending: Mapping[str, object]
) -> dict[str, bool | None]:
    """None means not retained by a historical receipt, never a successful check."""
    checks: dict[str, bool | None] = {
        "slot": row.get("pending") == spec["pending"],
        "fields": draft_matches(row.get("draft"), spec["draft"]),
        "board": None,
    }
    if "board" in pending:
        board = pending["board"]
        checks["board"] = (board is None or type(board) is int) and board == spec.get("board")
    if spec.get("status") in {"ambiguous_area", "ambiguous_problem"}:
        # Resolver evidence and the signed, client-facing pending object are distinct.
        checks["candidates"] = v2.candidate_match(row["audit"], spec, truth)
    if spec.get("status") == "ambiguous_problem":
        checks["options"] = None
        if "options" in pending:
            options = pending["options"]
            checks["options"] = (
                isinstance(options, list)
                and all(type(label) is str for label in options)
                and sorted(options) == sorted(truth[0]["labels"][:20])
            )
    return checks


def assess(
    key: str,
    question: Question,
    answer: Answer,
    spec: dict,
    truth: list[dict],
    observer: recovery_v2.Observer,
    *,
    followup: bool = False,
    parent_failed: bool = False,
) -> dict:
    # Keep all other v2.1 gates, including authenticated state and delivery consistency.
    result = recovery_v2.assess(
        key,
        question,
        answer,
        {k: v for k, v in spec.items() if k != "draft"},
        truth,
        observer,
        followup=followup,
        parent_failed=parent_failed,
    )
    if "draft" in spec:
        pending = answer.pending
        checks = draft_checks(
            result, spec, truth, pending.model_dump(include={"board", "options"}) if pending else {}
        )
        result["draft_checks"] = checks
        result["draft_match"] = all(checks.values())
        if not result["draft_match"]:
            result["failures"].append("draft_match")
            result["pass"] = False
    return result


def retained(row: dict, spec: dict, truth: list[dict]) -> dict:
    """Offline delta only. The frozen grader already measured the non-draft gates."""
    failures = list(row["failures"])
    checks = {}
    if "draft" in spec:
        checks = draft_checks(row, spec, truth, {})
        failures = [f for f in failures if f != "draft_match"]
        if False in checks.values():
            failures.append("draft_match")
    missing = [name for name, ok in checks.items() if ok is None]
    return {
        "case": row["case"],
        "group": row["group"],
        "v2_0": row["v2_0"]["passed"],
        "v2_1": row["pass"],
        "retained_pass": not failures,
        "full_pass": False if failures else None if missing else True,
        "draft_checks": checks,
        "not_retained": missing,
        "failures": failures,
    }
