"""Bounded, serial DeepSeek acceptance. No live call in freeze or the default evaluator."""

import argparse
import asyncio
import hashlib
import json
import math
from dataclasses import asdict
from datetime import UTC, datetime
from functools import partial
from pathlib import Path
from statistics import median

from backend.app.ai.contracts import USABLE, Answer, Question
from backend.app.ai.deepseek import DeepSeek, matches
from backend.app.ai.orchestrator import ToolCallingStrategy, sanitized_trace
from backend.app.ai.provider import Call, ProviderError, configured_provider
from backend.app.ai.registry import resolve_area
from backend.app.api.reads import read
from backend.app.db.reader import Reader, create_pool
from backend.app.services.coverage import dataset
from evaluation.ai.evaluate import HERE, PRIVATE, Recorder, parameters, score
from evaluation.ai.oracle import VERSION, population, verify

FILES = {
    "original": ("questions.json", "expected.json"),
    "holdout": ("holdout.json", "holdout-expected.json"),
}
FROZEN = PRIVATE / "phase1a2-freeze.json"
SMOKE = {"brooklyn": 97504, "month": 91574}


def manifest() -> dict:
    files = [HERE / n for pair in FILES.values() for n in pair]
    files += [HERE / n for n in ("evaluate.py", "oracle.py", "campaign.py")]
    files += sorted((HERE.parents[1] / "backend/app/ai").glob("*.py"))
    return {
        str(p.relative_to(HERE.parents[1])): hashlib.sha256(p.read_bytes()).hexdigest()
        for p in files
    }


def corpus(name: str) -> tuple[list, dict]:
    questions, expected = FILES[name]
    cases = json.loads((HERE / questions).read_text())
    specs = json.loads((HERE / expected).read_text())
    if [q["id"] for q in cases] != list(specs) or len(cases) != (30 if name == "original" else 15):
        raise SystemExit("Unexpected corpus")
    return cases, specs


def freeze(db: Reader) -> None:
    if FROZEN.exists():
        raise SystemExit("Already frozen; refusing to overwrite")
    doc = {"files": manifest(), "measured_at": datetime.now(UTC).isoformat()}
    with db.snapshot() as conn:
        if dataset(conn)["coverage"].get("version") != VERSION:
            raise SystemExit("Edition mismatch")
        doc["context"] = population(conn)
        for name in FILES:
            _, specs = corpus(name)
            doc[name] = {key: verify(conn, spec) for key, spec in specs.items()}
    if any(doc["original"][key][0]["stats"]["count"] != count for key, count in SMOKE.items()):
        raise SystemExit("Smoke oracle mismatch")
    with FROZEN.open("x") as file:
        json.dump(doc, file, indent=2)
    print("Frozen two corpora, SQL truth, scoring, provider and tools. No model calls.")


def normalized(calls: list[tuple[str, dict]], spec: dict) -> list[tuple[str, dict]]:
    """Compare scope-bearing calls, not incidental resolver order, casing or nulls."""
    pairs = []
    for tool, args in calls:
        args = {k: v for k, v in args.items() if v is not None}
        if "dates" in spec and tool in {"resolve_area", "resolve_problem"}:
            continue
        if spec.get("tool") == "resolve_problem" and tool == "resolve_area":
            continue
        if tool == "get_data_coverage" and spec.get("tool") != tool and len(calls) > 1:
            continue
        if tool == "get_grouped_statistics":
            args.setdefault("limit", 5)
        if tool == "resolve_area" and isinstance(args.get("name"), str):
            matches = resolve_area(args["name"])
            args["name"] = [a.identifier for a in matches] if matches else args["name"].casefold()
        if tool == "resolve_problem" and isinstance(args.get("name"), str):
            args["name"] = args["name"].casefold()
        if spec.get("status") == "unavailable" and tool == "get_data_coverage":
            tool = spec["tool"]
        if (
            spec.get("dimension") == "problems"
            and spec.get("limit") == 1
            and tool == "get_area_summary"
        ):
            tool = spec["tool"]
            args.update(dimension="problems", limit=1)
        pairs.append((tool, args))
    return sorted(pairs, key=lambda pair: json.dumps(pair, sort_keys=True))


def assess(
    answer: Answer, spec: dict, truth: list[dict], calls: list[Call], followup: bool
) -> dict:
    strict = score(answer, spec, truth, calls)
    expected = normalized(parameters(spec), spec)
    actual = normalized([(c.name, c.arguments) for c in calls], spec)
    selected = [t for t, _ in actual] == [t for t, _ in expected]
    # Reorder comparison rows by canonical place for grading only. Auxiliary local
    # resolution/coverage calls may differ; never substitute oracle values for outputs.
    evidence = list(answer.evidence)
    if spec.get("tool") == "resolve_problem":
        # The strict baseline uses the last call. In a parallel discovery batch
        # the last result might instead be a successfully resolved borough.
        evidence.sort(key=lambda item: item.tool_name == "resolve_problem")
    if "dates" in spec and any(e.scope and e.tool_name != "get_data_coverage" for e in evidence):
        evidence = [e for e in evidence if e.tool_name != "get_data_coverage"]
    if "compare" in spec:
        order = {b: i for i, b in enumerate(spec["compare"])}
        evidence.sort(key=lambda e: order.get(e.scope.borough, -1) if e.scope else -1)
    if spec.get("dimension") == "problems" and spec.get("limit") == 1:
        for i, item in enumerate(evidence):
            if item.tool_name == "get_area_summary" and item.data and item.data.items:
                # Summary already shows the leading label/count, but has no truncation flag.
                evidence[i] = item.model_copy(
                    update={
                        "data": item.data.model_copy(update={"dimension": "problems", "limit": 1})
                    }
                )
                truth = [{k: v for k, v in t.items() if k != "truncated"} for t in truth]
    result = score(answer.model_copy(update={"evidence": evidence}), spec, truth, None)
    result.grounding = strict.grounding
    scoped = [e for e in evidence if e.scope]
    metrics = asdict(result)
    metrics.update(
        tools=selected,
        parameters=actual == expected if expected else None,
        exact_path=strict.tools,
        exact_arguments=strict.parameters,
    )
    if truth and "scope" in truth[0]:
        pairs = list(zip(scoped, truth, strict=False))
        full = len(scoped) == len(truth)
        for metric, fields in (
            ("geography", ("borough", "district")),
            ("temporal", ("start", "end_inclusive")),
            ("category", ("category_label",)),
        ):
            metrics[metric] = full and all(
                getattr(e.scope, k) == t["scope"][k] for e, t in pairs for k in fields
            )
        metrics["coverage"] = (
            full
            and all(
                e.coverage is not None
                and e.coverage.status == t["coverage"]
                and e.provenance.edition == VERSION
                for e, t in pairs
            )
            and result.status
        )
        if result.numerical is not None:
            result.numerical &= answer.status in USABLE and bool(answer.references)
            metrics["numerical"] = result.numerical
    if spec.get("status") == "unsupported":
        metrics["unsupported"] = result.refusal
    if spec.get("status") in {"ambiguous_area", "ambiguous_problem", "clarify"}:
        metrics["ambiguity"] = result.refusal
    if followup:
        metrics["inheritance"] = bool(result.scope and result.status)
    metrics["pass"] = result.passed()
    return metrics


def classify(answer: Answer, metrics: dict) -> str | None:
    if metrics["pass"]:
        return None
    if answer.status == "budget_exhausted":
        return "execution budget exhaustion"
    if answer.status.startswith("database") or answer.status in {"unverified", "suppressed"}:
        return "query-service failure"
    if answer.execution.failure == "invalid_arguments" or answer.status == "invalid_parameters":
        return "invalid arguments"
    if answer.status == "provider_failure":
        return "provider failure"
    if not metrics["grounding"]:
        return "unsupported numerical claim"
    if any(e.scope for e in answer.evidence):
        for field, reason in (
            ("geography", "wrong geographic resolution"),
            ("temporal", "wrong date interpretation"),
            ("category", "wrong category resolution"),
        ):
            if metrics.get(field) is False:
                return reason
    if not metrics["tools"] and answer.evidence:
        return "incorrect tool selection"
    if metrics["parameters"] is False and answer.evidence:
        return "invalid arguments"
    return "intent misunderstanding"


def distribution(values: list[float]) -> dict | None:
    if not values:
        return None
    return {
        "n": len(values),
        "sum": round(sum(values), 9),
        "median": round(median(values), 3),
        "p95": sorted(values)[math.ceil(0.95 * len(values)) - 1],
        "max": max(values),
    }


def summarize(results: dict) -> dict:
    metrics = {}
    for field in sorted(
        {k for row in results.values() for k, v in row.items() if isinstance(v, bool)}
    ):
        tested = [v[field] for v in results.values() if v.get(field) is not None]
        metrics[field] = [sum(tested), len(tested)]
    traces = [row["trace"] for row in results.values()]
    for field in (
        "elapsed_ms",
        "db_ms",
        "verification_ms",
        "model_ms",
        "http_ms",
        "overhead_ms",
        "model_calls",
        "tool_calls",
        "retries",
    ):
        metrics[field] = distribution([t[field] for t in traces])
    metrics["per_verification_ms"] = distribution(
        [
            e["verification_ms"]
            for t in traces
            for e in t["tools"]
            if e["verification_ms"] is not None
        ]
    )
    attempts = [a for t in traces for a in t["attempts"]]
    metrics["per_http_ms"] = distribution([a["http_ms"] for a in attempts])
    metrics["requests"] = len(attempts)
    for field in (
        "input_tokens",
        "output_tokens",
        "cache_hit_tokens",
        "cache_miss_tokens",
        "estimated_usd",
        "reserved_usd",
    ):
        reported = [a[field] for a in attempts if a[field] is not None]
        metrics[field] = {
            "reported": len(reported),
            "sum": round(sum(reported), 9) if reported else None,
        }
    return metrics


def receipt(phase: str) -> Path:
    return PRIVATE / f"phase1a2-{phase}.json"


def prerequisite(phase: str, model: str, digest: str) -> None:
    for earlier in ("smoke", "original"):
        if phase == earlier:
            return
        path = receipt(earlier)
        if not path.is_file():
            raise SystemExit(f"Missing {earlier} prerequisite")
        prior = json.loads(path.read_text())
        if not prior["complete"] or prior["model"] != model or prior["freeze"] != digest:
            raise SystemExit(f"Incomplete or mismatched {earlier} prerequisite")
        if earlier == "smoke" and prior["metrics"]["pass"] != [2, 2]:
            raise SystemExit("Smoke failed; paid evaluation prohibited")


async def run(phase: str, db: Reader, provider: DeepSeek) -> None:
    if not FROZEN.is_file():
        raise SystemExit("Freeze both corpora first")
    raw = FROZEN.read_bytes()
    doc = json.loads(raw)
    digest = hashlib.sha256(raw).hexdigest()
    if doc["files"] != manifest():
        raise SystemExit("Frozen files changed; stop for review")
    prerequisite(phase, provider.model, digest)
    name = "original" if phase == "smoke" else phase
    cases, specs = corpus(name)
    if phase == "smoke":
        cases = cases[:2]
    with db.snapshot() as conn:
        if (
            dataset(conn)["coverage"].get("version") != VERSION
            or population(conn) != doc["context"]
        ):
            raise SystemExit("Edition mismatch")
    observer = Recorder(provider)
    strategy = ToolCallingStrategy(observer)
    results, threads = {}, {}
    report = dict(
        model=provider.model,
        freeze=digest,
        measured_at=datetime.now(UTC).isoformat(),
        complete=False,
        results=results,
        planned=len(cases),
    )
    path = receipt(phase)
    if path.exists():
        raise SystemExit("Receipt exists. Do not repeat a paid run without review.")
    path.touch(mode=0o600, exist_ok=False)
    for case in cases:
        key, thread = case["id"], case.get("thread")
        observer.calls.clear()
        question = Question(message=case["question"], history=threads.get(thread, []))
        answer = await strategy.run(question, partial(read, None, db))
        grade = assess(answer, specs[key], doc[name][key], observer.calls, thread in threads)
        if thread:
            threads[thread] = answer.history
        if phase == "smoke":
            x = answer.execution
            grade["protocol"] = bool(
                x.provider == "deepseek"
                and matches(x.model, x.returned_model)
                and x.input_tokens
                and x.output_tokens
                and x.attempts[-1].finish_reason == "stop"
                and any(a.finish_reason == "tool_calls" for a in x.attempts)
                and all(e.status == "success" for e in answer.evidence)
                and grade["parameters"]
                and grade["tools"]
            )
            grade["pass"] &= grade["protocol"]
        failure = (
            "provider failure"
            if grade.get("protocol") is False and grade["status"]
            else classify(answer, grade)
        )
        results[key] = {**grade, "failure": failure, "trace": sanitized_trace(answer)}
        print(key, failure or "pass", answer.status, answer.execution.failure or "-", flush=True)
        report.update(metrics=summarize(results), complete=len(results) == len(cases))
        temp = path.with_suffix(".tmp")
        temp.write_text(json.dumps(report, indent=2))
        temp.replace(path)
        if (phase == "smoke" and not grade["pass"]) or answer.execution.failure in {
            "campaign",
            "ledger_unavailable",
            "usage_limit",
            "authentication",
            "missing_key",
            "balance",
            "forbidden",
            "invalid_model",
            "model_mismatch",
            "unverified",
            "database_unavailable",
            "rate_limit",
        }:
            break
    print(json.dumps(report["metrics"]))
    if not report["complete"] or report["metrics"]["pass"][0] != len(cases):
        raise SystemExit(1)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("phase", choices=("freeze", "smoke", *FILES))
    phase = parser.parse_args().phase
    PRIVATE.mkdir(mode=0o700, parents=True, exist_ok=True)
    pool = create_pool()
    try:
        db = Reader(pool)
        if phase == "freeze":
            freeze(db)
            return
        try:
            provider = configured_provider(evaluation=True)
        except ProviderError as exc:
            raise SystemExit(f"DeepSeek configuration rejected: {exc.category}") from None
        if not isinstance(provider, DeepSeek):
            raise SystemExit("Approved DeepSeek configuration required")
        asyncio.run(run(phase, db, provider))
    finally:
        pool.dispose()


if __name__ == "__main__":
    main()
