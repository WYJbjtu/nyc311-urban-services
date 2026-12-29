"""One observation-only experiment. `freeze` and `check` never call a paid provider."""

import argparse
import ast
import asyncio
import importlib.util
import json
import os
from functools import partial
from hashlib import sha256
from pathlib import Path
from types import ModuleType

from pydantic import ValidationError

from backend.app.ai.billing import LEDGER, PRICING
from backend.app.ai.boundary import approved
from backend.app.ai.contracts import Answer, Question
from backend.app.ai.deepseek import BUILDS, SYSTEM, DeepSeek
from backend.app.ai.geography import resolve_area
from backend.app.ai.orchestrator import ToolCallingStrategy, sanitized_trace
from backend.app.ai.provider import Call, configured_provider
from backend.app.ai.registry import DEFINITIONS, TOOLS
from backend.app.ai.resources import HISTORICAL, Policy, identifier, now
from backend.app.ai.telemetry import TracedReader
from backend.app.api.reads import read
from backend.app.db.reader import Reader, create_pool
from backend.app.services.coverage import dataset
from evaluation.ai.evaluate import PRIVATE
from evaluation.ai.oracle import VERSION, population
from evaluation.ai.phase1a3 import FILES, SETS, SIZES, corpus, manifest, regression, truth
from evaluation.ai.v2 import REVISION, Observer, assess

BASE = PRIVATE / "phase1a4"
OUT = BASE / "observe-01"
ANCESTOR = BASE / "ancestor"
FREEZE = OUT / "manifest.json"
STARTED = OUT / "started.json"
CAMPAIGN = "phase1a4-observe-01"
OLD = PRIVATE / "phase1a3/freeze.json"
PRIOR = PRIVATE / "phase1a2-freeze.json"
ORDER = ("fresh", "original", "holdout")
MODEL = "deepseek-flash"
CHANGED = {
    "backend/app/ai/" + n + ".py"
    for n in ("billing", "contracts", "deepseek", "orchestrator", "resources", "telemetry")
} | {
    "backend/app/api/ai.py",
    "scripts/ai_research.py",
    "frontend/src/api/assistant.ts",
    "frontend/src/pages/Assistant.tsx",
    "frontend/tests/assistant.test.tsx",
    "tests/test_ai.py",
    "tests/test_deepseek.py",
    "tests/test_observability.py",
    "evaluation/ai/phase1a4.py",
    "evaluation/ai/resources_report.py",
}
STOP = {
    "authentication",
    "balance",
    "invalid_model",
    "forbidden",
    "missing_key",
    "model_mismatch",
    "rate_limit",
    "missing_meter",
    "ledger_unavailable",
    "database_unavailable",
    "unverified",
    "approval",
    "network",
    "connect",
    "transient",
    "server_error",
    "no_progress",
    "cancelled",
    "disclosure",
}


def require(check: bool, reason: str) -> None:
    if not check:
        raise SystemExit(reason)


def digest(path: Path) -> str:
    return sha256(path.read_bytes()).hexdigest()


def fingerprint(files: dict) -> str:
    return sha256(json.dumps(files, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def save(path: Path, data: dict) -> str:
    """An interrupted write is a stop condition, never permission to replay."""
    raw = json.dumps(data, ensure_ascii=False, allow_nan=False, indent=2).encode()
    with path.open("xb") as handle:
        handle.write(raw)
        handle.flush()
        os.fsync(handle.fileno())
        os.fchmod(handle.fileno(), 0o400)
    return digest(path)


def verify_history() -> dict:
    require(
        digest(OLD) == "23e1a7c7d73bd75767e0db140d6657e0239230ce1128d2fc4a4220da4dc6eb3d",
        "Phase 1A.3 receipt mismatch",
    )
    require(
        digest(PRIOR) == "d9c934e5d479da8097b96ff208fd99900f5b8207687ea7136ddf866e638671af",
        "Phase 1A.2 receipt mismatch",
    )
    require(
        digest(BASE / "blocked-preflight-01.json")
        == "851d8205363236a5b2758848c00d8224b1af53b0fe7e9d8ebb2b211a420f7cb0",
        "Blocked receipt mismatch",
    )
    for line in (OLD.parent / "previous.sha256").read_text().splitlines():
        expected, name = line.split("  ", 1)
        require(digest(Path(name)) == expected, "Prior history or evaluator changed")
    for name, value in json.loads(PRIOR.read_bytes())["files"].items():
        path = PRIVATE / "frozen-source" / name
        require(
            digest(path if path.exists() else Path(name)) == value, "Historical source mismatch"
        )
    ancestor = json.loads(OLD.read_bytes())
    for name, value in ancestor["files"].items():
        require(digest(ANCESTOR / name) == value, "Ancestor snapshot changed")
    require(ancestor["revision"] == REVISION == "scope-v2.0", "Scoring drift")
    return ancestor


def current() -> dict:
    files = manifest()
    for name in ("tests/test_observability.py",):
        files[name] = digest(Path(name))
    return files


def invariants(old: dict, files: dict) -> list[str]:
    changed = sorted(n for n in old.keys() | files.keys() if old.get(n) != files.get(n))
    require(set(changed) == CHANGED, "Unexpected code drift")
    name = "backend/app/ai/deepseek.py"

    def protocol(path: Path) -> list[str]:
        return [
            ast.dump(n)
            for n in ast.parse(path.read_bytes()).body
            if isinstance(n, ast.FunctionDef)
            and n.name == "payload"
            or isinstance(n, ast.Assign)
            and getattr(n.targets[0], "id", None) in {"ENDPOINT", "SYSTEM", "BUILDS"}
        ]

    require(
        protocol(ANCESTOR / name) == protocol(Path(name)), "Prompt, wire protocol or model drift"
    )
    contracts = "backend/app/ai/contracts.py"
    require(
        (ANCESTOR / contracts).read_bytes().split(b"class Attempt(")[0]
        == Path(contracts).read_bytes().split(b"class Attempt(")[0],
        "Tool schema or state changed",
    )
    require(
        Policy.configured().mode == "observe" and len(DEFINITIONS) == 7,
        "Expected observe and seven tools",
    )
    return changed


def archived(name: str) -> ModuleType:
    path = PRIVATE / "frozen-source" / name
    require(digest(path) == json.loads(PRIOR.read_bytes())["files"][name], "Archive not verified")
    spec = importlib.util.spec_from_file_location("historical_" + path.stem, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def baseline() -> ModuleType:
    # Both files are hash pinned. Historical name normalization is for scoring only.
    evaluator = archived("evaluation/ai/campaign.py")
    evaluator.resolve_area = archived("backend/app/ai/registry.py").resolve_area
    return evaluator


def privacy() -> dict:
    checks = {}
    for group in ORDER:
        questions, _ = corpus(group)
        checks[group] = sum(approved(Question(message=item["question"])) for item in questions)
    require(
        not approved(Question(message="Show precise coordinates and raw records")),
        "Disclosure check failed",
    )
    return {
        "initial_public_question_screen_passes": checks,
        "history": "signed, rechecked before transmission",
        "external_tools": False,
    }


def verify_db(db: Reader, ancestor: dict) -> None:
    with db.snapshot() as c:
        require(
            dataset(c)["coverage"].get("version") == VERSION
            and population(c) == ancestor["context"],
            "Read policy or edition mismatch",
        )


def freeze(db: Reader) -> None:
    require(not FREEZE.exists() and not STARTED.exists(), "Already frozen or launched")
    old = verify_history()
    files = current()
    changed = invariants(old["files"], files)
    baseline()
    # SQL expectations are verified by equality only. The fresh set never enters regression().
    doc = truth(db, list(SETS))
    require(
        all(doc[k] == old[k] for k in (*ORDER, "context", "fresh_specs", "protocol")),
        "SQL truth or protocol changed",
    )
    OUT.mkdir(parents=True, mode=0o700, exist_ok=True)
    offline = {}
    for group in FILES:
        run = asyncio.run(regression(db, doc, group))
        require(
            run["metrics"]["pass"] == [SIZES[group]] * 2
            and run["metrics"]["external_attempts"] == 0,
            "Offline regression failed",
        )
        offline[group] = dict(
            metrics=run["metrics"], sha256=save(OUT / f"offline-{group}.json", run)
        )
    require(files == current(), "Drift while freezing")
    record = dict(
        created=now(),
        campaign=CAMPAIGN,
        order=ORDER,
        planned=SIZES,
        ancestor_receipt=digest(OLD),
        ancestor_fingerprint=fingerprint(old["files"]),
        implementation=fingerprint(files),
        files=files,
        changed=changed,
        protocol=REVISION,
        model=MODEL,
        build=BUILDS[MODEL],
        temperature=0,
        thinking="disabled",
        stream=False,
        prompt_sha256=sha256(SYSTEM.encode()).hexdigest(),
        tools_sha256=fingerprint(DEFINITIONS),
        policy="observe",
        reference_only=HISTORICAL.model_dump(exclude_none=True),
        disabled_enforcement=[
            "cumulative spend",
            "requests",
            "ui allowance",
            "total deadline",
            "rounds",
            "tools",
        ],
        retained=[
            "read-only repeatable read",
            "edition per batch",
            "5s statement",
            "9s provider turn",
            "one transient retry",
            "768 output tokens",
            "12KiB tool result",
            "cancellation",
            "non-progress termination",
            "two UI slots",
            "typed validation",
            "disclosure checks",
        ],
        instrumentation=[
            "usage-v2 start/finish",
            "per-run spans",
            "SQL category timings",
            "crossings",
            "dual scoring",
        ],
        privacy=privacy(),
        database=doc["context"],
        pricing=PRICING,
        regression=offline,
        historical_reservations_sha256=digest(PRIVATE / "phase1a2-reservations.jsonl"),
        test_receipt=digest(BASE / "validation.json"),
    )
    print("Successor fingerprint", record["implementation"], "manifest", save(FREEZE, record))


def check() -> dict:
    old = verify_history()
    info = json.loads(FREEZE.read_bytes())
    files = current()
    require(
        info["files"] == files
        and info["implementation"] == fingerprint(files)
        and info["changed"] == invariants(old["files"], files),
        "Implementation changed",
    )
    require(
        digest(BASE / "validation.json") == info["test_receipt"]
        and all(
            digest(OUT / f"offline-{g}.json") == info["regression"][g]["sha256"] for g in FILES
        ),
        "Regression evidence drift",
    )
    require(
        info["tools_sha256"] == fingerprint(DEFINITIONS) and info["privacy"] == privacy(),
        "Protocol drift",
    )
    print("Verified", info["implementation"], digest(FREEZE), flush=True)
    return old


def diagnostic(calls: dict[tuple[int, str], Call], answer: Answer) -> list[dict]:
    rows = []
    for (batch, wire_id), call in calls.items():
        name = call.name if call.name in TOOLS else "unknown"
        valid = False
        if name != "unknown":
            try:
                TOOLS[name][0].model_validate(call.arguments)
                valid = True
            except ValidationError:
                pass
        item = next((e for e in answer.evidence if e.batch == batch and e.call_id == wire_id), None)
        d = dict(
            batch=batch,
            tool=name,
            proposed_schema_valid=valid,
            evidence=item.query_id if item else None,
            executed_status=item.status if item else "not_dispatched",
        )
        if name == "resolve_area" and valid:
            d["raw_candidate_count"] = len(resolve_area(call.arguments["name"]))
            d["resolved_candidate_count"] = len(item.data.areas) if item and item.data else None
        rows.append(d)
    return rows


async def live(db: Reader, expected_digest: str) -> None:
    require(not STARTED.exists(), "This campaign already started; no replay")
    require(digest(FREEZE) == expected_digest, "Review the frozen manifest first")
    old = check()
    verify_db(db, old)
    provider = configured_provider(evaluation=True)
    require(
        isinstance(provider, DeepSeek) and provider.model == MODEL and provider.transport is None,
        "Expected official DeepSeek Flash",
    )
    if LEDGER.exists():
        require(
            not any(
                json.loads(line)["campaign_id"] == CAMPAIGN
                for line in LEDGER.read_bytes().splitlines()
            ),
            "Existing usage for this campaign",
        )
    original = baseline()
    observer = Observer(provider)
    planner = ToolCallingStrategy(observer, policy=Policy.configured(), campaign_id=CAMPAIGN)
    require(planner.policy.mode == "observe", "Unexpected enforcement")
    save(
        STARTED,
        dict(
            started=now(),
            order=ORDER,
            session=planner.session_id,
            campaign=CAMPAIGN,
            manifest=expected_digest,
        ),
    )
    completed = {}
    stop = None
    for group in ORDER:
        questions, specs = corpus(group)
        threads = {}
        for case in questions:
            require(
                current() == json.loads(FREEZE.read_bytes())["files"]
                and digest(FREEZE) == expected_digest,
                "Drift; preserve partial run",
            )
            key = case["id"]
            thread = case.get("thread", key)
            previous = threads.get(thread)
            prior = previous[0] if previous else None
            question = Question(
                message=case["question"],
                history=prior.history if prior else [],
                pending=prior.pending if prior else None,
            )
            observer.calls.clear()
            traces = []
            planner.trace_sink = traces.append
            target = OUT / f"{group}-{key}.json"
            require(not target.exists(), "Never replace a receipt")
            try:
                answer = await planner.run(
                    question,
                    partial(read, None, db),
                    conversation_id=prior.execution.conversation_id if prior else identifier(),
                )
                grade = assess(
                    key,
                    question,
                    answer,
                    specs[key],
                    old[group][key],
                    observer,
                    followup=bool(previous),
                    parent_failed=bool(previous and not previous[1]),
                )
                v1 = (
                    original.assess(
                        answer,
                        specs[key],
                        old[group][key],
                        list(observer.calls.values()),
                        bool(previous),
                    )
                    if group in FILES
                    else None
                )
                detail = diagnostic(observer.calls, answer)
                trace = sanitized_trace(answer)
                trace.update(evaluated=grade["pass"], evaluated_grounding=grade["grounding"])
                grade.update(
                    trace=trace, proposals=detail, original_evaluator=v1, case=key, group=group
                )
                completed[target.name] = save(target, grade)
            except BaseException:
                if not target.exists():
                    save(
                        target,
                        dict(
                            case=key,
                            group=group,
                            interrupted=True,
                            trace=traces[-1] if traces else None,
                        ),
                    )
                raise
            threads[thread] = (answer, grade["pass"])
            print(group, key, trace["status"], len(trace["attempts"]), flush=True)
            if trace["failure"] in STOP or trace["status"] in STOP:
                stop = trace["failure"] or trace["status"]
                break
        if stop:
            break
    finish = dict(
        finished=now(),
        manifest=expected_digest,
        receipts=completed,
        stop=stop,
        complete=len(completed) == sum(SIZES.values()),
    )
    print("End", len(completed), stop, save(OUT / "end.json", finish), flush=True)
    require(finish["complete"], "Incomplete; no automatic rerun")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("freeze", "check", "live"))
    parser.add_argument("--approved-manifest", default="")
    args = parser.parse_args()
    if args.action == "check":
        check()
        return
    pool = create_pool()
    try:
        db = TracedReader(pool)
        if args.action == "freeze":
            freeze(db)
        else:
            asyncio.run(live(db, args.approved_manifest))
    finally:
        pool.dispose()


if __name__ == "__main__":
    main()
