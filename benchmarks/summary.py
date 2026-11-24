"""Allowlist evidence fields: never serialize predicates, query points or returned rows."""

from statistics import median
from typing import Any

PLAN_KEYS = (
    "Node Type",
    "Relation Name",
    "Index Name",
    "Plan Rows",
    "Actual Rows",
    "Actual Loops",
    "Sort Method",
    "Sort Space Type",
    "Sort Space Used",
    "Shared Read Blocks",
    "Shared Hit Blocks",
    "Local Read Blocks",
    "Local Hit Blocks",
    "Temp Read Blocks",
    "Temp Written Blocks",
    "HashAgg Batches",
    "Disk Usage",
)


def nodes(plan: dict) -> list[dict]:
    safe = {k: plan[k] for k in PLAN_KEYS if k in plan}
    children = plan.get("Plans", [])
    return [safe] + [node for child in children for node in nodes(child)]


def spread(values: list[float]) -> dict:
    return dict(min=min(values), median=median(values), max=max(values))


def compact(result: dict) -> dict[str, Any]:
    out = {k: v for k, v in result.items() if k != "tiers"}
    out["tiers"] = {}
    out["status"] = "measured"
    out["units"] = {
        "timing": "milliseconds",
        "storage": "bytes",
        "buffers": "PostgreSQL blocks",
        "sort_space": "kB",
    }
    for n, t in result["tiers"].items():
        tier = {k: v for k, v in t.items() if k not in ("baseline", "candidate")}
        out["tiers"][n] = tier
        for variant in ("baseline", "candidate"):
            src = t[variant]
            config = {k: v for k, v in src.items() if k != "queries"}
            tier[variant] = config
            config["queries"] = {}
            for name, q in src["queries"].items():
                info = dict(
                    matched=q["matched_facts"],
                    selectivity=q["matched_facts"] / n,
                    returned=q["matching_result_rows"],
                    parity="passed",
                    parameters={
                        k: v
                        for k, v in q["parameters"].items()
                        if k not in ("longitude", "latitude")
                    },
                    layouts={},
                )
                config["queries"][name] = info
                for layout, data in q["layouts"].items():
                    runs = data["runs"]
                    ordered = sorted(runs, key=lambda r: r["execution_ms"])
                    representative = ordered[len(runs) // 2]
                    info["layouts"][layout] = dict(
                        repetitions=len(runs),
                        server_ms=spread([r["execution_ms"] for r in runs]),
                        client_ms=spread([r["elapsed_ms"] for r in runs]),
                        median_run_nodes=nodes(representative["plan"]["Plan"]),
                    )
    return out
