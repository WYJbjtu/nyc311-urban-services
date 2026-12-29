"""Offline only: development regression and a non-overwriting SQL/implementation freeze."""

import argparse
import asyncio
import json
from collections import Counter
from datetime import UTC, datetime
from functools import partial
from hashlib import sha256

from backend.app.ai.contracts import Question
from backend.app.ai.fake import Deterministic
from backend.app.ai.orchestrator import ToolCallingStrategy, sanitized_trace
from backend.app.api.reads import read
from backend.app.db.reader import Reader, create_pool
from backend.app.services.coverage import dataset
from evaluation.ai.campaign import FILES, distribution
from evaluation.ai.evaluate import HERE, PRIVATE
from evaluation.ai.oracle import VERSION, population, verify
from evaluation.ai.v2 import PROTOCOL, REVISION, Observer, assess

OUTPUT = PRIVATE / "phase1a3"
SETS = {**FILES, "fresh": ("fresh-v2.json", "fresh-v2-expected.json")}
SIZES = PROTOCOL["sets"]


def corpus(name: str) -> tuple[list, dict]:
    questions, specs = [json.loads((HERE / p).read_bytes()) for p in SETS[name]]
    if len(specs) != SIZES[name] or list(specs) != [q["id"] for q in questions]:
        raise SystemExit("Incomplete or inconsistent corpus")
    return questions, specs


def manifest() -> dict[str, str]:
    root = HERE.parents[1]
    files = list((root / "backend/app").rglob("*.py")) + list(HERE.glob("*.py"))
    files += [HERE / n for pair in SETS.values() for n in pair]
    files.append(HERE / "protocol-v2.json")
    files += [
        root / p
        for p in (
            "uv.lock",
            "scripts/ai_research.py",
            "frontend/src/api/assistant.ts",
            "frontend/src/pages/Assistant.tsx",
            "frontend/tests/assistant.test.tsx",
            "tests/test_ai_database.py",
            "tests/test_deepseek.py",
            "tests/test_ai.py",
            "tests/test_fidelity.py",
            "tests/test_evaluator_v2.py",
        )
    ]
    return {str(p.relative_to(root)): sha256(p.read_bytes()).hexdigest() for p in sorted(files)}


def truth(db: Reader, names: list[str]) -> dict:
    doc = {
        "revision": REVISION,
        "measured_at": datetime.now(UTC).isoformat(),
        "files": manifest(),
        "protocol": PROTOCOL,
    }
    if VERSION != PROTOCOL["edition"]:
        raise SystemExit("Wrong protocol edition")
    with db.snapshot() as c:
        if dataset(c)["coverage"].get("version") != VERSION:
            raise SystemExit("Unverified edition")
        doc["context"] = population(c)
        for name in names:
            _, specs = corpus(name)
            if name == "fresh":
                doc["fresh_specs"] = specs
            doc[name] = {key: verify(c, spec) for key, spec in specs.items()}
            for key, expected in doc[name].items():
                for item in expected:
                    if "scope" not in item:
                        continue
                    state = specs[key].get("status", "success")
                    if state == "success" and item.get("stats", {}).get("count") == 0:
                        raise SystemExit(f"Review zero-observation expectation: {key}")
                    if item["coverage"] != ("complete" if state in {"empty", "success"} else state):
                        raise SystemExit(f"Coverage mismatch: {key}")
    raw = (PRIVATE / "phase1a2-freeze.json").read_bytes()
    if (
        sha256(raw).hexdigest()
        != "d9c934e5d479da8097b96ff208fd99900f5b8207687ea7136ddf866e638671af"
    ):
        raise SystemExit("Historical freeze digest mismatch")
    prior = json.loads(raw)
    for name in FILES:
        if doc[name] != prior[name]:
            raise SystemExit("Historical aggregate truth changed")
    if manifest() != doc["files"]:
        raise SystemExit("Implementation changed during verification")
    return doc


def summarize(results: dict) -> dict:
    rows = list(results.values())
    traces = [r["trace"] for r in rows]
    report = {}
    for k in sorted({k for r in rows for k, v in r.items() if type(v) is bool} - {"parent_failed"}):
        values = [r[k] for r in rows if type(r.get(k)) is bool]
        report[k] = [sum(values), len(values)]
    for field in ("elapsed_ms", "db_ms", "validation_ms", "model_ms", "overhead_ms"):
        report[field] = distribution([t[field] for t in traces])
    groups = [
        [e["verification_ms"] for e in t["tools"] if e["verification_ms"] is not None]
        for t in traces
    ]
    report["checks_per_turn"] = dict(Counter(map(len, groups)))
    report["per_check_ms"] = distribution([value for group in groups for value in group])
    report["substitutions"] = [
        key
        for key, r in results.items()
        if r["trace"]["status"] in {"success", "partial", "empty"}
        and (r.get("geography") is False or r.get("temporal") is False)
    ]
    report["external_attempts"] = sum(len(t["attempts"]) for t in traces)
    report["failed_checks"] = dict(Counter(k for row in rows for k in row["failures"]))
    return report


async def regression(db: Reader, doc: dict, name: str) -> dict:
    if name not in FILES:
        raise ValueError("Fresh corpus is sealed, not a development test")
    cases, specs = corpus(name)
    threads, results = {}, {}
    for case in cases:
        key, thread = case["id"], case.get("thread")
        prev = threads.get(thread)
        question = Question(
            message=case["question"],
            history=prev[0].history if prev else [],
            pending=prev[0].pending if prev else None,
        )
        observer = Observer(Deterministic())
        answer = await ToolCallingStrategy(observer).run(question, partial(read, None, db))
        row = assess(
            key,
            question,
            answer,
            specs[key],
            doc[name][key],
            observer,
            followup=bool(prev),
            parent_failed=bool(prev and not prev[1]),
        )
        row["trace"] = sanitized_trace(answer)
        results[key] = row
        if thread:
            threads[thread] = answer, row["pass"]
        if not row["pass"]:
            print(name, key, answer.status, [k for k, v in row.items() if v is False], flush=True)
    return {"metrics": summarize(results), "results": results}


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("freeze", "regress", "check"))
    action = parser.parse_args().action
    if action == "check":
        path = OUTPUT / "freeze.json"
        document = json.loads(path.read_bytes())
        if document["files"] != manifest() or document["protocol"] != PROTOCOL:
            raise SystemExit("Frozen inputs changed; stop for review")
        print(
            "Manifest matches. Compare receipt hash with the separate acceptance record:",
            sha256(path.read_bytes()).hexdigest(),
        )
        return
    freeze = action == "freeze"
    OUTPUT.mkdir(mode=0o700, parents=True, exist_ok=True)
    target = OUTPUT / (
        "freeze.json" if freeze else f"offline-{datetime.now(UTC):%Y%m%dT%H%M%SZ}.json"
    )
    if target.exists():
        raise SystemExit("Receipt exists; refusing to overwrite")
    pool = create_pool()
    try:
        db = Reader(pool)
        doc = truth(db, list(SETS if freeze else FILES))
        if not freeze:
            for name in FILES:
                doc[name] = asyncio.run(regression(db, doc, name))
                print(name, doc[name]["metrics"], flush=True)
        if manifest() != doc["files"]:
            raise SystemExit("Source drift during measurement")
        with target.open("x") as f:
            json.dump(doc, f, indent=2)
        print(target.name, sha256(target.read_bytes()).hexdigest())
    finally:
        pool.dispose()
    if not freeze and any(doc[name]["metrics"]["pass"][0] != SIZES[name] for name in FILES):
        raise SystemExit(1)


if __name__ == "__main__":
    main()
