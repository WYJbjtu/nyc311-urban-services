"""Serial read-only acceptance. No setup, acquisition or provider fallback."""

import argparse
import asyncio
import json
import math
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from functools import partial
from pathlib import Path
from statistics import median

from backend.app.ai.contracts import Answer, Question
from backend.app.ai.fake import Deterministic
from backend.app.ai.orchestrator import AnalysisStrategy, ToolCallingStrategy, sanitized_trace
from backend.app.ai.provider import Call, Exchange, Provider, Turn, configured_provider
from backend.app.api.reads import read
from backend.app.db.reader import Reader, create_pool
from backend.app.services.coverage import dataset
from evaluation.ai.oracle import VERSION, population, verify

HERE = Path(__file__).resolve().parent
PRIVATE = HERE.parents[1] / ".local/ai"


class Recorder:
    """Observe argument choices only in memory; do not persist model messages or arguments."""

    def __init__(self, inner: Provider) -> None:
        self.inner, self.model = inner, inner.model
        self.name = getattr(inner, "name", "unknown")
        self.calls: list[Call] = []

    async def complete(
        self, question: Question, history: list[Exchange], tools: list[dict]
    ) -> Turn:
        turn = await self.inner.complete(question, history, tools)
        self.calls.extend(turn.calls)
        return turn


@dataclass
class Evaluation:
    status: bool
    grounding: bool
    scope: bool | None = None
    numerical: bool | None = None
    tools: bool | None = None
    parameters: bool | None = None
    refusal: bool | None = None

    def passed(self) -> bool:
        return False not in asdict(self).values()


def parameters(spec: dict) -> list[tuple[str, dict]]:
    if "tool" not in spec:
        return []
    if "name" in spec:
        return [(spec["tool"], {"name": spec["name"]})]
    expected = [("resolve_problem", {"name": spec["resolve"]})] if "resolve" in spec else []
    for borough in spec.get("compare", [spec.get("borough")]):
        args = {
            k: spec[k]
            for k in ("district", "category_label", "dimension", "granularity", "limit")
            if k in spec
        }
        args.update(start=spec["dates"][0], end_inclusive=spec["dates"][1])
        if borough:
            args["borough"] = borough
        expected.append((spec["tool"], args))
    return expected


def grounded(answer: Answer) -> bool:
    usable = {e.query_id: e for e in answer.evidence if e.status in {"success", "empty", "partial"}}
    if answer.status not in {"success", "empty", "partial"}:
        return not answer.references and not answer.actions
    lines = answer.answer.splitlines()
    if not answer.references or len(answer.references) != len(lines):
        return False
    for line, reference in zip(lines, answer.references, strict=True):
        ident, _, field = reference.partition("#")
        if ident not in usable or not line.startswith(f"[{ident.split(':')[-1]}]"):
            return False
        item = usable[ident]
        try:
            target = item.model_dump()
            for key in field.split("."):
                target = target[int(key)] if isinstance(target, list) else target[key]
        except (KeyError, IndexError, TypeError, ValueError):
            return False
        if target is None:
            return False
        if field == "data.stats.count" and not (
            f"{target:,} observed requests" in line or f"观测到 {target:,} 条请求" in line
        ):
            return False
        if field == "data.stats" and (
            (
                f"{target['eligible']:,} eligible" not in line
                and f"有 {target['eligible']:,} 条符合条件" not in line
            )
            or target["hours"] is not None
            and f"{target['hours']:,.2f} wall-clock hours" not in line
            and f"{target['hours']:,.2f} 小时" not in line
        ):
            return False
        if field == "data.items.0" and f"({target['count']:,})" not in line:
            return False
    return True


def score(answer: Answer, spec: dict, truth: list[dict], calls: list[Call] | None) -> Evaluation:
    outcome = Evaluation(
        status=answer.status == spec.get("status", "success"), grounding=grounded(answer)
    )
    if calls is not None:
        expected = parameters(spec)
        actual = [(c.name, {k: v for k, v in c.arguments.items() if v is not None}) for c in calls]
        outcome.tools = [tool for tool, _ in actual] == [tool for tool, _ in expected]
        if expected:
            outcome.parameters = actual == expected
    if spec.get("status") in {
        "unsupported",
        "clarify",
        "ambiguous_area",
        "ambiguous_problem",
        "invalid_parameters",
        "unavailable",
    }:
        outcome.refusal = outcome.status and not any(
            e.data and (e.data.stats or e.data.items) for e in answer.evidence
        )
    if "candidates" in spec or spec.get("tool") == "resolve_problem":
        data = answer.evidence[-1].data if answer.evidence else None
        outcome.refusal &= bool(
            data
            and (
                [a.identifier for a in data.areas] == spec["candidates"]
                if "candidates" in spec
                else data.labels == truth[0]["labels"]
            )
        )
    if not truth or "scope" not in truth[0]:
        return outcome
    scoped = [e for e in answer.evidence if e.scope]
    outcome.scope = len(scoped) == len(truth) and all(
        e.scope.model_dump() == t["scope"]
        and e.coverage
        and e.coverage.status == t["coverage"]
        and e.provenance.edition == VERSION
        for e, t in zip(scoped, truth, strict=True)
    )
    if "items" in truth[0] or "stats" in truth[0]:
        outcome.numerical = len(scoped) == len(truth)
        for item, want in zip(scoped, truth, strict=False):
            data = item.data
            if not data:
                outcome.numerical = False
                break
            if "stats" in want:
                actual_stats = data.stats.model_dump() if data.stats else {}
                outcome.numerical &= all(
                    k in actual_stats
                    and (
                        actual_stats[k] == v
                        or isinstance(v, float)
                        and actual_stats[k] is not None
                        and math.isclose(actual_stats[k], v, rel_tol=1e-10)
                    )
                    for k, v in want["stats"].items()
                )
            if "items" in want:
                outcome.numerical &= [[r.label, r.count] for r in data.items] == want["items"]
            if "truncated" in want:
                outcome.numerical &= data.truncated == want["truncated"]
                outcome.scope &= data.limit == spec["limit"] and data.dimension == spec["dimension"]
            if "granularity" in spec:
                outcome.scope &= data.granularity == spec["granularity"]
    return outcome


async def evaluate(strategy: AnalysisStrategy, db: Reader, observer: Recorder | None) -> dict:
    cases = json.loads((HERE / "questions.json").read_text())
    specs = json.loads((HERE / "expected.json").read_text())
    with db.snapshot() as c:
        if dataset(c)["coverage"].get("version") != VERSION:
            raise RuntimeError("Unverified installed population")
        context = population(c)
        truth = {key: verify(c, spec) for key, spec in specs.items()}
    PRIVATE.mkdir(mode=0o700, parents=True, exist_ok=True)
    (PRIVATE / "truth.json").write_text(
        json.dumps({"context": context, "expected": truth}, indent=2)
    )
    threads, results = {}, {}
    for case in cases:
        key, thread = case["id"], case.get("thread")
        if observer:
            observer.calls.clear()
        question = Question(message=case["question"], history=threads.get(thread, []))
        answer = await strategy.run(question, partial(read, None, db))
        if thread:
            threads[thread] = answer.history
        grading = score(answer, specs[key], truth[key], observer.calls if observer else None)
        results[key] = {
            "pass": grading.passed(),
            **asdict(grading),
            "trace": sanitized_trace(answer),
        }
        print(key, "pass" if grading.passed() else asdict(grading), flush=True)
    metrics = {}
    for metric in ("pass", *Evaluation.__annotations__):
        tested = [v[metric] for v in results.values() if v[metric] is not None]
        metrics[metric] = [sum(tested), len(tested)]
    for metric in (
        "model_calls",
        "tool_calls",
        "input_tokens",
        "output_tokens",
        "db_ms",
        "model_ms",
        "elapsed_ms",
    ):
        values = [r["trace"][metric] for r in results.values()]
        metrics[metric] = (
            None
            if None in values
            else {"sum": round(sum(values), 2), "median": median(values), "max": max(values)}
        )
    return {
        "measured_at": datetime.now(UTC).isoformat(),
        "context": context,
        "metrics": metrics,
        "results": results,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--live", action="store_true")
    live = parser.parse_args().live
    provider = configured_provider() if live else Deterministic()
    if live and getattr(provider, "name", None) == "deepseek":
        raise SystemExit("Use evaluation.ai.campaign with the required smoke gate")
    if live and isinstance(provider, Deterministic):
        raise SystemExit("No approved live provider configured")
    recorder = Recorder(provider)
    pool = create_pool()
    try:
        report = asyncio.run(evaluate(ToolCallingStrategy(recorder), Reader(pool), recorder))
    finally:
        pool.dispose()
    target = PRIVATE / ("live.json" if live else "deterministic.json")
    target.write_text(json.dumps(report, indent=2))
    print(json.dumps(report["metrics"]))
    passed, total = report["metrics"]["pass"]
    if not total or passed != total:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
