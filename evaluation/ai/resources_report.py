"""Offline-only reductions of immutable case receipts; never rescore or infer missing usage."""

import json
import math
from collections import Counter, defaultdict
from statistics import mean, median

from evaluation.ai.phase1a4 import FREEZE, ORDER, OUT, PRIVATE, corpus, digest, require, save


def dist(values: list) -> dict:
    data = sorted(x for x in values if x is not None)
    if not data:
        return {"n": 0}
    return dict(
        n=len(data),
        min=data[0],
        median=median(data),
        p90=data[math.ceil(0.9 * len(data)) - 1],
        p95=data[math.ceil(0.95 * len(data)) - 1],
        max=data[-1],
        mean=round(mean(data), 12),
        sum=round(sum(data), 12),
    )


def measurements(rows: list[dict]) -> dict:
    traces = [r["trace"] for r in rows]
    fields = (
        "model_calls",
        "tool_calls",
        "input_tokens",
        "output_tokens",
        "estimated_usd",
        "elapsed_ms",
        "model_ms",
        "http_ms",
        "db_ms",
        "verification_ms",
        "overhead_ms",
        "validation_ms",
        "cache_hit_tokens",
        "cache_miss_tokens",
        "reasoning_tokens",
        "retries",
        "successful_responses",
        "failed_requests",
        "recovery_attempts",
        "repeated_calls",
    )
    out = {k: dist([t[k] for t in traces]) for k in fields}
    out["requests"] = dist([len(t["attempts"]) for t in traces])
    out["operations"] = dist([len(t["operations"]) for t in traces])
    return out


def split(rows: list[dict]) -> dict:
    return {
        name: measurements([r for r in rows if passed is None or r["pass"] == passed])
        for name, passed in [("all", None), ("passed", True), ("failed", False)]
    }


def scores(rows: list[dict]) -> dict:
    report = {}
    for key in sorted(
        {k for r in rows for k, v in r.items() if type(v) is bool} - {"parent_failed"}
    ):
        values = [r[key] for r in rows if type(r.get(key)) is bool]
        report[key] = [sum(values), len(values)]
    return report


def group(rows: list[dict]) -> dict:
    traces = [r["trace"] for r in rows]
    attempts = [a for t in traces for a in t["attempts"]]
    operations = [o for t in traces for o in t["operations"]]
    queries = [q for o in operations for q in o["queries"]]
    tools = [e for t in traces for e in t["timeline"]]
    proposals = [p for r in rows for p in r["proposals"]]
    return dict(
        metrics=scores(rows),
        resources=split(rows),
        statuses=Counter(t["status"] for t in traces),
        termination=Counter(t["termination"] for t in traces),
        rounds=Counter(t["model_calls"] for t in traces),
        tool_counts=Counter(t["tool_calls"] for t in traces),
        models=Counter(a["returned_model"] or "unknown" for a in attempts),
        finish=Counter(a["finish_reason"] or "unknown" for a in attempts),
        tiers=Counter(a["tier"] or "unknown" for a in attempts),
        requests={
            k: dist([a[k] for a in attempts])
            for k in (
                "input_tokens",
                "cache_hit_tokens",
                "cache_miss_tokens",
                "output_tokens",
                "reasoning_tokens",
                "estimated_usd",
                "hypothetical_usd",
                "reserved_usd",
                "http_ms",
            )
        },
        operations=Counter(o["status"] for o in operations),
        checkout=dist([o["checkout_ms"] for o in operations]),
        transaction=dist([o["transaction_ms"] for o in operations]),
        sql={
            kind: dist([q["elapsed_ms"] for q in queries if q["kind"] == kind])
            for kind in sorted({q["kind"] for q in queries})
        },
        per_check=dist([e["verification_ms"] for t in traces for e in t["tools"]]),
        tools=Counter(e["tool"] for e in tools),
        tool_outcomes=Counter(e["status"] for e in tools),
        proposals=[sum(p["proposed_schema_valid"] for p in proposals), len(proposals)],
        failures={r["case"]: r["failures"] for r in rows if not r["pass"]},
        substitutions=[
            r["case"]
            for r in rows
            if r["trace"]["status"] in {"success", "empty", "partial"}
            and (r.get("geography") is False or r.get("temporal") is False)
        ],
    )


def shadow(rows: list[dict]) -> dict:
    events = []
    for row in rows:
        t = row["trace"]
        for event in t["crossings"]:
            at = event["offset_ms"]
            later = [a["estimated_usd"] for a in t["attempts"] if a["offset_ms"] >= at]
            events.append(
                dict(
                    case=row["case"],
                    passed=row["pass"],
                    **event,
                    later_request_cost=None if None in later else sum(later),
                    remaining_ms=round(t["elapsed_ms"] - at, 3),
                )
            )
    alternatives = {}
    for name, key, limits in [
        ("rounds", "model_calls", [1, 2, 3, 4]),
        ("tools", "tool_calls", [1, 2, 3, 6]),
        ("elapsed_ms", "elapsed_ms", [3000, 5000, 9000, 25000]),
    ]:
        alternatives[name] = {}
        for limit in limits:
            hit = [r for r in rows if r["trace"][key] > limit]
            alternatives[name][limit] = dict(tasks=len(hit), passed=sum(r["pass"] for r in hit))
    return dict(events=events, alternatives=alternatives)


def paired(rows: list[dict]) -> dict:
    history = {
        k: v
        for g in ("original", "holdout")
        for k, v in json.loads((PRIVATE / f"phase1a2-{g}.json").read_bytes())["results"].items()
    }
    pairs = {}
    for label in ("original_evaluator", "v2"):
        groups = {"fail_pass": [], "pass_pass": [], "pass_fail": [], "fail_fail": []}
        for r in rows:
            prior = history[r["case"]]["pass"]
            current = (r if label == "v2" else r[label])["pass"]
            key = ("pass" if prior else "fail") + "_" + ("pass" if current else "fail")
            groups[key].append(r["case"])
        pairs[label] = groups
    pairs["grader_difference"] = [
        r["case"] for r in rows if r["original_evaluator"]["pass"] != r["pass"]
    ]
    pairs["current_v1"] = scores([r["original_evaluator"] for r in rows])
    pairs["unpaired"] = sorted(set(history) - {r["case"] for r in rows})
    return pairs


def report() -> dict:
    end = json.loads((OUT / "end.json").read_bytes())
    require(end["manifest"] == digest(FREEZE), "Manifest checksum mismatch")
    sets = {}
    missing = {}
    by_type = defaultdict(list)
    for name in ORDER:
        cases, specs = corpus(name)
        sets[name] = []
        missing[name] = []
        for case in cases:
            key = case["id"]
            path = OUT / f"{name}-{key}.json"
            if path.name not in end["receipts"]:
                missing[name].append(key)
                continue
            require(digest(path) == end["receipts"][path.name], "Receipt modified")
            row = json.loads(path.read_bytes())
            sets[name].append(row)
            spec = specs[key]
            kind = "comparison" if "compare" in spec else spec.get("tool", spec.get("status"))
            by_type[kind].append(row)
    sets["historical"] = sets["original"] + sets["holdout"]
    sets["all"] = sets["fresh"] + sets["historical"]
    return dict(
        end_sha256=digest(OUT / "end.json"),
        unattempted=missing,
        groups={k: group(v) for k, v in sets.items()},
        by_type={
            k: dict(pass_count=sum(r["pass"] for r in v), resources=split(v))
            for k, v in by_type.items()
        },
        shadow=shadow(sets["all"]),
        paired=paired(sets["historical"]),
    )


if __name__ == "__main__":
    print("Report SHA-256", save(OUT / "report.json", report()))
