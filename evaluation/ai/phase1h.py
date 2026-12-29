"""Local single-pass product sample. No automatic repeats; SQL and accounting are offline."""

import argparse
import asyncio
import hashlib
import json
import os
from collections import Counter, defaultdict
from decimal import Decimal
from math import ceil, isclose
from pathlib import Path
from statistics import median
from time import perf_counter

import httpx

from backend.app.ai.decisions import Reply, public_question
from backend.app.ai.resources import identifier
from backend.app.ai.semantic import Table
from backend.app.ai.semantic import verify as edition
from backend.app.db.reader import Reader, create_pool
from evaluation.ai.product_oracle import verify, verify_contrast

ROOT = Path(__file__).resolve().parents[2] / ".local/ai/phase1h"
SAMPLE = ROOT / "live"
URL = "http://127.0.0.1:18733/api/v1/ai/"


def load(path: Path) -> dict:
    return json.loads(path.read_bytes())


def save(path: Path, data: object) -> None:
    with path.open("x", encoding="utf8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2, allow_nan=False)


def old(name: str) -> str:
    return load(ROOT.parent / "phase1g/A" / f"{name}.json")["question"]


def plan() -> dict:
    # Deliberate one-question cross-profile control; no repeated stochastic attempts.
    return {
        **{mode: [(mode, old("method-1"))] for mode in ("fast", "thinking", "deep")},
        "math": [
            (
                "fast",
                "Suppose a share increases from 26.15% to 35.72%. "
                "How many percentage points does it increase?",
            ),
            ("adaptive", "假设布鲁克林有10万条投诉，其中2万条是停车问题，占比是多少？"),
            (
                "thinking",
                "假设五个日计数分别是 3、11、17、18、46，均值和中位数是多少？"
                "请用计算工具，不要查库。",
            ),
        ],
        "thread": [
            *(("fast", old(f"transfer-{i}")) for i in range(1, 6)),
            (
                "thinking",
                "Return to the earlier heating analysis. Which borough contributed the most, "
                "and how many extra requests did it have?",
            ),
            ("adaptive", "New topic: how many requests were created in Brooklyn in October 2025?"),
            (
                "adaptive",
                "Would that count support a causal claim about service quality? "
                "Propose a falsifiable study with a comparison group.",
            ),
            (
                "fast",
                "回到之前布朗克斯的类别排名。第二名与第三名的占比相差多少个百分点？请用计算工具。",
            ),
        ],
        "rank": [("fast", old(f"en-{i}")) for i in (1, 2, 3)],
        "explore": [("fast", old("discovery-1"))],
        "mix": [
            (
                "deep",
                "For Brooklyn and Queens, show the monthly share of Illegal Parking among all "
                "local requests in April, May and June 2025. Does the borough ordering persist? "
                "Include a table.",
            )
        ],
        "concept": [
            (
                "adaptive",
                "Explain why a median closure time can fall even though the slowest cases "
                "take longer. No data lookup.",
            )
        ],
        "heat": [("fast", old("diagnostic-1"))],
    }


async def live() -> None:
    cases = plan()
    assert all(public_question(q) for turns in cases.values() for _, q in turns)
    SAMPLE.mkdir(mode=0o700)
    save(SAMPLE / "plan.json", cases)
    async with httpx.AsyncClient(
        base_url=URL, trust_env=False, timeout=httpx.Timeout(None, connect=5)
    ) as client:
        cap = (await client.get("capabilities")).raise_for_status().json()
        assert cap["provider"] == "deepseek" and cap["resource_policy"] == "observe"
        lanes = asyncio.Semaphore(2)

        async def thread(name: str) -> None:
            headers = {
                "x-cityquery-session": identifier(),
                "x-cityquery-conversation": identifier(),
            }
            parent = None
            async with lanes:
                for n, (mode, q) in enumerate(cases[name], 1):
                    start = perf_counter()
                    r = await client.post(
                        "chat",
                        headers=headers,
                        json={"profile": mode, "message": q, "parent": parent},
                    )
                    elapsed = perf_counter() - start
                    body = r.raise_for_status().json()
                    parent = body.pop("parent")
                    key = f"{name}-{n}"
                    save(
                        SAMPLE / f"{key}.json",
                        {"question": q, "profile": mode, "reply": body, "wall_s": elapsed},
                    )
                    x = body["execution"]
                    print(
                        key, x["model"], body["status"], x["failure"], round(elapsed, 2), flush=True
                    )
                    if x["failure"] in {
                        "authentication",
                        "balance",
                        "approval",
                        "network",
                        "connection",
                        "quota",
                        "unverified",
                    }:
                        raise RuntimeError("Stop campaign: provider or edition unavailable")

        await thread("fast")
        first = load(SAMPLE / "fast-1.json")["reply"]["execution"]
        if not first["successful_responses"]:
            raise RuntimeError("Stop campaign: preflight returned no completion")
        await asyncio.gather(*(thread(name) for name in cases if name != "fast"))
    save(
        SAMPLE / "seal.json",
        {p.name: hashlib.sha256(p.read_bytes()).hexdigest() for p in SAMPLE.glob("*.json")},
    )


def sealed(sample: Path) -> dict:
    cases = load(sample / "plan.json")
    files = load(sample / "seal.json")
    assert set(files) == {"plan.json"} | {
        f"{name}-{i}.json" for name, turns in cases.items() for i in range(1, len(turns) + 1)
    }
    assert all(hashlib.sha256((sample / k).read_bytes()).hexdigest() == v for k, v in files.items())
    return cases


def arithmetic(r: Reply) -> int:
    # Reconstruct each disclosed calculator input from the audited SQL result or
    # user operand. Do not call the product calculator or its metric resolver.
    tables = {t.id: t for t in r.evidence}
    for c in r.calculations:
        values = []
        for arg in c.args:
            if isinstance(arg, str):
                t, *row, key = arg.split(".")
                source = tables[t]
                arg = getattr(source.rows[int(row[0]) - 1] if row else source, key)
            values.append(Decimal(str(arg)))
        assert list(map(float, values)) == c.values
        match c.op:
            case "subtract":
                expected = values[0] - values[1]
            case "percent":
                expected = values[0] * 100 / values[1]
            case "mean":
                expected = sum(values) / len(values)
            case "median":
                expected = median(values)
            case _:
                raise AssertionError(f"Audit unexpected operation independently: {c.op}")
        assert isclose(c.value, float(expected), rel_tol=1e-12)
    return len(r.calculations)


def audit(sample: Path) -> None:
    assert not os.getenv("DEEPSEEK_API_KEY")
    cases = sealed(sample)
    counts = Counter()
    pool = create_pool()
    db = Reader(pool)
    try:
        with db.snapshot() as c:
            edition(c)
            anchors = c.exec_driver_sql("""
              SELECT count(*), count(*) FILTER (WHERE administrative_area='BROOKLYN'
              AND created_at >= '2025-10-01' AND created_at < '2025-11-01')
              FROM public.service_requests
            """).one()
            assert anchors[0] == 3022059
            print("accepted / Brooklyn October", tuple(anchors))
        if sample == SAMPLE:
            # No published evidence on these failures; check the requested populations
            # separately rather than giving the product credit for our queries.
            with db.snapshot() as c:
                ranks = c.exec_driver_sql("""
                    WITH counts AS (
                        SELECT extract(month from created_at) AS m, category_label, count(*) n
                        FROM service_requests JOIN categories USING (category_id)
                        WHERE administrative_area='BRONX'
                          AND created_at >= '2025-09-01' AND created_at < '2025-11-01'
                        GROUP BY 1, 2
                    ), ranked AS (
                        SELECT m::int,category_label,n, rank() OVER w AS position,
                            round(n*100.0/sum(n) OVER (PARTITION BY m),4) AS share
                        FROM counts WINDOW w AS (PARTITION BY m ORDER BY n DESC)
                    ) SELECT * FROM ranked WHERE position<=5 OR category_label IN
                        ('Blocked Driveway','HEAT/HOT WATER') ORDER BY m,position
                """).all()
                print("Bronx ranks", [tuple(row) for row in ranks])
            with db.snapshot() as c:
                shares = c.exec_driver_sql("""
                    SELECT administrative_area,extract(month from created_at)::int,
                        count(*) FILTER (WHERE category_label='Illegal Parking'), count(*)
                    FROM service_requests JOIN categories USING (category_id)
                    WHERE administrative_area IN ('BROOKLYN','QUEENS')
                      AND created_at >= '2025-04-01' AND created_at < '2025-07-01'
                    GROUP BY 1,2 ORDER BY 1,2
                """).all()
                print(
                    "local parking shares",
                    [(b, m, n, d, round(100 * n / d, 2)) for b, m, n, d in shares],
                )
            with db.snapshot() as c:
                heat = c.exec_driver_sql("""
                    SELECT administrative_area,
                        count(*) FILTER (WHERE created_at < '2025-10-01') AS sep,
                        count(*) FILTER (WHERE created_at >= '2025-10-01') AS oct
                    FROM service_requests JOIN categories USING (category_id)
                    WHERE category_label='HEAT/HOT WATER'
                      AND created_at >= '2025-09-01' AND created_at < '2025-11-01'
                    GROUP BY 1 ORDER BY 1
                """).all()
                net = sum(o - s for _, s, o in heat)
                assert net == 28261
                print(
                    "heating", [(b, s, o, o - s, round(100 * (o - s) / net, 2)) for b, s, o in heat]
                )
        for name, turns in cases.items():
            index: dict[str, Table] = {}
            for n, (mode, q) in enumerate(turns, 1):
                data = load(sample / f"{name}-{n}.json")
                assert (mode, q) == (data["profile"], data["question"])
                r = Reply.model_validate(data["reply"])
                assert r.execution.policy == "observe" and r.execution.profile == mode
                for t in sorted(r.evidence + r.supporting, key=lambda t: int(t.id[1:])):
                    clean = t.model_copy(update={"reused": False})
                    if t.reused:
                        assert index[t.id] == clean
                        counts["reuse"] += 1
                    elif t.query:
                        with db.snapshot() as c:
                            c.exec_driver_sql("SET LOCAL ROLE pg_read_all_data")
                            counts["rows"] += verify(c, t)
                        counts["tables"] += 1
                        counts["paired"] += bool(t.query.baseline)
                    else:
                        verify_contrast(t, index)
                        counts["contrast"] += 1
                    index[t.id] = clean
                counts["calculations"] += arithmetic(r)
    finally:
        pool.dispose()
    print(counts)
    print(
        "pp / share / mean / median",
        Decimal("35.72") - Decimal("26.15"),
        20000 * 100 / 100000,
        sum([3, 11, 17, 18, 46]) / 5,
        median([3, 11, 17, 18, 46]),
    )


def report(sample: Path) -> None:
    grouped = defaultdict(list)
    for name, turns in sealed(sample).items():
        for n, (mode, _q) in enumerate(turns, 1):
            key = f"{name}-{n}"
            d = load(sample / f"{key}.json")
            r = d["reply"]
            x = r["execution"]
            grouped[mode].append(x)
            grouped["total"].append(x)
            print(
                key,
                mode,
                x["model"],
                r["status"],
                x["model_calls"],
                x["tool_calls"],
                x["verification_issues"],
                x["unanswered"],
                "\n",
                r["answer"],
                "\n",
            )
    attempts = [a for x in grouped["total"] for a in x["attempts"]]
    for mode, items in grouped.items():
        print(
            mode,
            len(items),
            "median ms",
            median(x["elapsed_ms"] for x in items),
            "p95 ms",
            sorted(x["elapsed_ms"] for x in items)[ceil(0.95 * len(items)) - 1],
            Counter(x["outcome"] for x in items),
            {
                k: round(sum(x[k] or 0 for x in items), 8)
                for k in (
                    "model_calls",
                    "tool_calls",
                    "removed_claims",
                    "repairs",
                    "checked_metrics",
                    "input_tokens",
                    "cache_hit_tokens",
                    "cache_miss_tokens",
                    "output_tokens",
                    "reasoning_tokens",
                    "estimated_usd",
                    "elapsed_ms",
                    "overhead_ms",
                    "semantic_ms",
                    "context_ms",
                    "db_ms",
                    "http_ms",
                    "model_ms",
                    "verification_ms",
                    "validation_ms",
                    "recovery_ms",
                )
            },
        )
    ledger = [json.loads(line) for line in (ROOT / "usage-v2.jsonl").read_text().splitlines()]
    assert len({a["request_id"] for a in attempts}) == len(attempts)
    for a in attempts:
        pair = [d for d in ledger if d["request_id"] == a["request_id"]]
        assert [d["event"] for d in pair] == ["start", "finish"]
        assert a["tier"] == "off_peak" and a["http_status"] == 200
        assert a["input_tokens"] == a["cache_hit_tokens"] + a["cache_miss_tokens"]
        assert (a["reasoning_tokens"] or 0) <= a["output_tokens"]
        hit, miss, out = {"deepseek-flash": (3, 150, 600), "deepseek-v4-pro": (22, 660, 1980)}[
            pair[0]["model"]
        ]
        usd = (
            a["cache_hit_tokens"] * hit + a["cache_miss_tokens"] * miss + a["output_tokens"] * out
        ) / 1e9
        assert isclose(usd, a["estimated_usd"], rel_tol=1e-12)
        assert all(
            pair[1].get(k) == a.get(k)
            for k in (
                "input_tokens",
                "output_tokens",
                "reasoning_tokens",
                "cache_hit_tokens",
                "estimated_usd",
            )
        )
    print(
        "attempts",
        len(attempts),
        Counter(a["stage"] for a in attempts),
        Counter(a["returned_model"] for a in attempts),
        Counter(t["tool"] for x in grouped["total"] for t in x["timeline"]),
        "repair USD",
        sum(a["estimated_usd"] for a in attempts if a["stage"] == "repair"),
        "repair HTTP ms",
        sum(a["http_ms"] for a in attempts if a["stage"] == "repair"),
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("action", choices=["paid-live", "audit", "report"])
    parser.add_argument("--browser", action="store_true", help="Review the separate UI capture")
    args = parser.parse_args()
    path = ROOT / "browser" if args.browser else SAMPLE
    if args.action == "paid-live":
        if args.browser:
            parser.error("Browser captures are read-only here.")
        asyncio.run(live())
    elif args.action == "audit":
        audit(path)
    else:
        report(path)
