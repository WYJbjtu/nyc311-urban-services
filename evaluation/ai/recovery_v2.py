"""scope-v2.1: v2.0 unmodified plus failed-reference and delivery consistency gates."""

from backend.app.ai.boundary import trusted
from backend.app.ai.contracts import USABLE, Answer, Question
from backend.app.ai.provider import Exchange, Turn
from backend.app.ai.resources import CURRENT
from evaluation.ai import v2

REVISION = "scope-v2.1"


class Observer(v2.Observer):
    async def complete(
        self, question: Question, history: list[Exchange], tools: list[dict]
    ) -> Turn:
        turn = await self.inner.complete(question, history, tools)
        # Rejected proposals are never appended to the provider transcript. The
        # actual round, not len(history), binds their replacements to the DB batch.
        meter = CURRENT.get()
        batch = meter.trace.model_calls if meter else len(history) + 1
        for call in turn.calls:
            self.calls[batch, call.id] = call
        return turn


def consistent(question: Question, answer: Answer) -> bool:
    x = answer.execution
    if x.published_ids != [e.query_id for e in answer.evidence]:
        return False
    if not trusted(
        Question(
            message=question.message,
            history=answer.history,
            pending=answer.pending,
            attempted=answer.attempted,
        )
    ):
        return False
    if answer.status not in USABLE:
        return (
            x.outcome not in {"normal_success", "recovered_success", "degraded_success", "partial"}
            and not x.fallback
            and not answer.references
            and not answer.actions
            and not answer.interpretation
            and answer.history == question.history
            and not any(e.data and (e.data.items or e.data.stats) for e in answer.evidence)
        )
    if answer.pending or answer.attempted or not answer.references:
        return False
    if answer.status == "partial":
        return x.outcome == "partial" and not x.fallback and not answer.actions
    if x.fallback or x.outcome == "degraded_success":
        rows = [e for e in answer.evidence if e.scope]
        return bool(
            x.fallback
            and x.outcome == "degraded_success"
            and x.validated
            and rows
            and not answer.interpretation
            and any(r.strategy == "renderer" and r.resolved for r in x.recovery)
            and all(
                e.provenance.edition == v2.VERSION
                and e.coverage
                and e.coverage.status == "complete"
                and e.status in {"success", "empty"}
                for e in rows
            )
        )
    return x.outcome == (
        "recovered_success" if x.recovery or x.attempted_parent else "normal_success"
    )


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
    result = v2.assess(
        key, question, answer, spec, truth, observer, followup=followup, parent_failed=parent_failed
    )
    previous = dict(
        passed=result["pass"],
        failures=list(result["failures"]),
        inheritance=result.get("inheritance"),
    )
    if question.attempted and "inheritance" in result:
        ok = bool(
            trusted(question)
            and answer.execution.attempted_parent
            and result["scope"]
            and question.attempted.conversation_id == answer.execution.conversation_id
        )
        result["inheritance"] = ok
        if ok:
            result["failures"] = [k for k in result["failures"] if k != "inheritance"]
        elif "inheritance" not in result["failures"]:
            result["failures"].append("inheritance")
    if "draft" in spec:
        draft = result.get("draft") or {}
        result["draft_match"] = bool(
            draft
            and all(draft.get(k) == v for k, v in spec["draft"].items())
            and answer.pending
            and answer.pending.board == spec.get("board")
            and (
                spec.get("status") != "ambiguous_problem"
                or sorted(answer.pending.options) == sorted(truth[0]["labels"][:20])
            )
        )
        if not result["draft_match"]:
            result["failures"].append("draft_match")
    result["consistent"] = consistent(question, answer)
    if not result["consistent"]:
        result["failures"].append("consistent")
    result["pass"] = not result["failures"]
    result["v2_0"] = previous
    return result
