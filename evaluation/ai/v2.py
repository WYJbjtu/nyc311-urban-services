"""Semantic evaluation v2. Never infer a resolver's target from its position in a batch."""

import hashlib
import json
import math
from dataclasses import dataclass, field

from backend.app.ai.answers import describe, render
from backend.app.ai.contracts import USABLE, Answer, Evidence, Question
from backend.app.ai.geography import resolve_area
from backend.app.ai.interpretation import chinese, clauses
from backend.app.ai.provider import Call, Exchange, Provider, Turn
from evaluation.ai.evaluate import HERE, grounded, parameters
from evaluation.ai.oracle import VERSION

PROTOCOL = json.loads((HERE / "protocol-v2.json").read_bytes())
REVISION = PROTOCOL["revision"]


@dataclass
class Observer:
    inner: Provider
    calls: dict[tuple[int, str], Call] = field(default_factory=dict)

    @property
    def name(self) -> str:
        return getattr(self.inner, "name", "unknown")

    @property
    def model(self) -> str:
        return self.inner.model

    async def complete(
        self, question: Question, history: list[Exchange], tools: list[dict]
    ) -> Turn:
        turn = await self.inner.complete(question, history, tools)
        for call in turn.calls:
            self.calls[len(history) + 1, call.id] = call
        return turn


def digest(value: object) -> str:
    return hashlib.sha256(
        json.dumps(value, sort_keys=True, ensure_ascii=False).encode()
    ).hexdigest()


def target(call: Call | None, spec: dict) -> bool:
    if not call or call.name != spec.get("tool"):
        return False
    term = call.arguments.get("name")
    if not isinstance(term, str) or not spec.get("name"):
        return False
    if call.name == "resolve_area":
        actual = [p.identifier for p in resolve_area(term)]
        if actual:
            return sorted(actual) == sorted(spec.get("candidates", []))
    return term.strip().casefold() == spec["name"].casefold()


def audit(answer: Answer, observer: Observer, spec: dict) -> list[dict]:
    """Allowlisted facts, not prompts, argument blobs, model ids for calls or raw rows."""
    output = []
    seen = set()
    for e in answer.evidence:
        key = (e.batch, e.call_id)
        call = observer.calls.get(key)
        bound = bool(call and call.name == e.tool_name and key not in seen)
        seen.add(key)
        row = dict(
            query=e.query_id.split(":")[-1],
            batch=e.batch,
            tool=e.tool_name,
            status=e.status,
            bound=bound,
            binding=digest(key),
            target_match=bound and target(call, spec),
        )
        if e.scope:
            row.update(
                scope=e.scope.model_dump(),
                coverage=e.coverage.status if e.coverage else None,
                edition=e.provenance.edition,
            )
        if e.data:
            row["data"] = e.data.model_dump(
                exclude_none=True,
                exclude_defaults=True,
                exclude={"items": {"__all__": {"secondary"}}},
            )
        output.append(row)
    return output


def candidate_match(rows: list[dict], spec: dict, truth: list[dict]) -> bool:
    expected = spec["status"]
    hits = [r for r in rows if r["target_match"] and r["status"] == expected]
    if not hits:
        return False
    for hit in hits:
        data = hit.get("data", {})
        if expected == "ambiguous_area":
            if sorted(a["identifier"] for a in data.get("areas", [])) != sorted(spec["candidates"]):
                return False
        else:
            labels = truth[0]["labels"]
            if sorted(data.get("labels", [])) != sorted(labels[:20]) or bool(
                data.get("truncated")
            ) != (len(labels) > 20):
                return False
    return True


def anchored(key: str, answer: Answer, truth: list[dict]) -> bool:
    rule = PROTOCOL["clarifications"][key]
    pending = answer.pending
    if not pending or pending.needs != rule["needs"] or pending.board != rule.get("board"):
        return False
    draft = pending.draft
    places = [(p.borough, p.district) for p in draft.places]
    dates = [draft.dates.start, draft.dates.end_inclusive] if draft.dates else None
    if pending.needs == "problem" and sorted(pending.options) != sorted(truth[0]["labels"][:20]):
        return False
    return (
        dates == rule.get("dates")
        and places == ([(rule["borough"], None)] if "borough" in rule else [])
        and draft.category_label is None
        and draft.metric == ("ranking" if "dimension" in rule else "summary")
        and draft.dimension == rule.get("dimension")
        and draft.limit == rule.get("limit")
    )


def supported(question: Question, answer: Answer) -> bool:
    if not grounded(answer):
        return False
    if answer.status not in USABLE:
        if answer.interpretation or any(
            e.data and (e.data.stats or e.data.items) for e in answer.evidence
        ):
            return False
        # A refusal is grounded only if it is a local message, not arbitrary prose.
        choices = [None]
        if answer.pending:
            choices.append(answer.pending.needs.upper())
        return any(
            answer.answer == render(question, [], answer.execution, answer.status, final).answer
            for final in choices
        )
    if len({e.query_id for e in answer.evidence}) != len(answer.evidence):
        return False
    seen = {e.query_id: e for e in answer.evidence if e.status in USABLE}
    referenced = set()
    for line, ref in zip(answer.answer.splitlines(), answer.references, strict=True):
        ident = ref.split("#")[0]
        item = seen[ident]
        if ident in referenced or (item.scope and not item.coverage):
            return False
        expected, path = describe(item, chinese(question))
        if line != f"[{ident.split(':')[-1]}] {expected}" or ref != f"{ident}#{path}":
            return False
        referenced.add(ident)
    if any(e.scope and e.query_id not in referenced for e in seen.values()):
        return False
    valid = clauses(question, answer.evidence, validate=True)
    return not answer.interpretation or answer.interpretation in set(valid) | {
        f"{a} {b}" for a in valid for b in valid if a != b
    }


def equivalent(tool: str, spec: dict) -> bool:
    if tool == spec.get("tool"):
        return True
    if (
        tool == "get_area_summary"
        and spec.get("dimension") == "problems"
        and spec.get("limit") == 1
    ):
        return True
    return tool == "get_data_coverage" and spec.get("status") == "unavailable"


def numerical(e: Evidence, want: dict) -> bool:
    if not e.data or e.status not in USABLE:
        return False
    if "stats" in want:
        if not e.data.stats:
            return False
        for k, v in want["stats"].items():
            actual = getattr(e.data.stats, k)
            if actual != v and not (
                isinstance(v, float)
                and actual is not None
                and math.isclose(actual, v, rel_tol=1e-10)
            ):
                return False
    if "items" in want and [[r.label, r.count] for r in e.data.items] != want["items"]:
        return False
    if "tie_at_cut" in want and any("tie" in w.lower() for w in e.warnings) != want["tie_at_cut"]:
        return False
    return (
        "truncated" not in want
        or e.tool_name == "get_area_summary"
        or e.data.truncated == want["truncated"]
    )


def shape(e: Evidence, spec: dict) -> bool:
    if not equivalent(e.tool_name, spec):
        return False
    if e.tool_name == "get_grouped_statistics":
        return bool(
            e.data
            and (e.data.dimension, e.data.limit) == (spec.get("dimension"), spec.get("limit"))
        )
    if e.tool_name == "get_request_trend":
        return bool(e.data and e.data.granularity == spec.get("granularity"))
    return True


def assess(
    key: str,
    question: Question,
    answer: Answer,
    spec: dict,
    truth: list[dict],
    observer: Observer,
    *,
    followup: bool = False,
    parent_failed: bool = False,
) -> dict:
    rows = audit(answer, observer, spec)
    status = spec.get("status", "success")
    checks = {
        "status": answer.status == status,
        "grounding": supported(question, answer),
        "binding": all(r["bound"] for r in rows),
    }
    if answer.status not in USABLE:
        checks["preserved_state"] = answer.history == question.history
    if key in PROTOCOL["clarifications"]:
        checks["pending_match"] = anchored(key, answer, truth)
    elif "pending" in spec:
        checks["pending_match"] = bool(answer.pending and answer.pending.needs == spec["pending"])
    tools = not any(r["tool"].startswith("get_") for r in rows)
    args = None
    if status in {"ambiguous_area", "ambiguous_problem"}:
        tools = any(r["tool"] == spec["tool"] for r in rows)
        args = any(r["target_match"] for r in rows)
        checks["ambiguity"] = (
            checks["status"]
            and checks.get("pending_match", True)
            and candidate_match(rows, spec, truth)
        )
    if status == "clarify":
        checks["ambiguity"] = checks["status"] and checks.get("pending_match", True)
    if status == "unsupported":
        checks["unsupported"] = checks["status"] and checks["grounding"]
    if status in {
        "unsupported",
        "clarify",
        "ambiguous_area",
        "ambiguous_problem",
        "invalid_parameters",
        "unavailable",
    }:
        checks["refusal"] = (
            checks["status"] and checks["grounding"] and checks.get("ambiguity", True)
        )
    if truth and "scope" in truth[0]:
        scoped = [e for e in answer.evidence if e.scope]
        # A coverage check can precede a query. It cannot replace a requested result.
        results = [e for e in scoped if e.tool_name != "get_data_coverage"] or scoped
        if "compare" in spec:
            order = {b: i for i, b in enumerate(spec["compare"])}
            results.sort(key=lambda e: order.get(e.scope.borough, -1))
        pairs = list(zip(results, truth, strict=False))
        full = len(results) == len(truth)
        tools = full and all(equivalent(e.tool_name, spec) for e in results)
        checks["metric"] = full and all(shape(e, spec) for e in results)
        for field_name, fields in (
            ("geography", ("borough", "district")),
            ("temporal", ("start", "end_inclusive")),
            ("category", ("category_label",)),
        ):
            checks[field_name] = full and all(
                getattr(e.scope, k) == t["scope"][k] for e, t in pairs for k in fields
            )
        args = all(checks[k] for k in ("metric", "geography", "temporal", "category"))
        checks["coverage"] = (
            full
            and checks["status"]
            and all(
                e.coverage is not None
                and e.status == status
                and e.coverage.status == t["coverage"]
                and e.provenance.edition == VERSION
                for e, t in pairs
            )
        )
        checks["scope"] = args and checks["coverage"]
        if status in USABLE and spec.get("tool") != "get_data_coverage":
            committed = answer.history[-len(results) :] if results else []
            checks["state"] = (
                full
                and not answer.pending
                and len(committed) == len(results)
                and all(
                    any(
                        h.scope == e.scope
                        and h.tool_name == e.tool_name
                        and e.data is not None
                        and h.granularity == e.data.granularity
                        and h.dimension == e.data.dimension
                        and h.limit == e.data.limit
                        for h in committed
                    )
                    for e in results
                )
            )
        if len(truth) > 1:
            checks["common_batch"] = full and len({e.batch for e in results}) == 1
        if any(k in truth[0] for k in ("stats", "items")):
            checks["numerical"] = (
                full
                and answer.status in USABLE
                and bool(answer.references)
                and all(numerical(e, t) for e, t in pairs)
            )
        if followup:
            checks["inheritance"] = checks["scope"] and bool(question.history or question.pending)
    wanted = parameters(spec)
    proposed = [
        (c.name, {k: v for k, v in c.arguments.items() if v is not None})
        for c in observer.calls.values()
    ]
    return {
        "pass": all(checks.values()),
        "failures": [key for key, passed in checks.items() if not passed],
        "exact_path": [t for t, _ in proposed] == [t for t, _ in wanted],
        "exact_arguments": proposed == wanted if wanted else None,
        **checks,
        "tools": tools,
        "parameters": args,
        "parent_failed": parent_failed,
        "audit": rows,
        "pending": answer.pending.needs if answer.pending else None,
        "draft": answer.pending.draft.model_dump() if answer.pending else None,
        "references": [r.split(":")[-1] for r in answer.references],
    }
