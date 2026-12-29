"""Replay frozen drafts, not final scores. No network, provider, database or writes."""

import re
from collections import Counter

from backend.app.ai.grounding import bind
from backend.app.ai.meaning import Comparison
from backend.app.ai.semantic import Query, Table
from evaluation.ai.phase1g_challenges import classify
from evaluation.ai.phase1h import ROOT, load
from evaluation.ai.reliability import evaluate, evidence

# Old synthetic populations plus one independently checked October anchor.
SUPPORTED = [
    "The share rose from 26.15% to 35.72%, a gain of 9.57 percentage points.",
    "按题设，2万除以10万等于20%。",
    "The average of 2, 4 and 9 is 5.",
    "A proposed study could compare two groups across 12 weeks.",
    "Housing characteristics may influence heating complaints.",
    "Brooklyn recorded 97,504 requests in October 2025.",
    "In March the Bronx had 7,144 requests.",
    "The Bronx share rose from [E2.1.before_share] to [E2.1.share].",
    "After excluding Illegal Parking, residential noise was [E5.1.share].",
    "Manhattan added [E2.2.delta] reports.",
    "Bronx: [E1.1.count] / [E1.1.base] = [E1.1.share].",
    "In this example, a change from 40 to 60 reports means a 50% increase.",
]
UNSUPPORTED = [
    "Brooklyn recorded 97,505 requests in October 2025.",
    "Queens recorded 97,504 requests in October 2025.",
    "Brooklyn recorded 97,504 requests in September 2025.",
    "Brooklyn recorded 97,504 requests in October 2024.",
    "In February the Bronx had 7,144 requests.",
    "HEAT/HOT WATER alone: [E3.1.share].",
    "Bronx: [E1.1.count] / [E5.1.base] = [E1.1.share].",
    "Bronx: [E1.1.share] of citywide requests.",
    "After excluding Illegal Parking, residential noise was [E1.1.share].",
    "Queens had [E2.1.count] reports.",
    "The Bronx rose by [E2.1.share_delta]%.",
    "曼哈顿的增量为[E2.2.net]。",
]


def focused() -> list[tuple[str, str]]:
    anchor = Table(
        id="E6",
        query=Query(start="2025-10-01", end_inclusive="2025-10-31", boroughs=["BROOKLYN"]),
        total=97504,
    )
    tables = [*evidence(), anchor]
    errors = []
    for i, text in enumerate(SUPPORTED):
        if bind(text, [] if i < 5 else tables).rejected:
            errors.append(("false positive", text))
    for text in UNSUPPORTED:
        if not bind(text, tables).rejected:
            errors.append(("false negative", text))
    return errors


def replay() -> None:
    root = ROOT.parent / "phase1g"
    decisions = Counter()
    for path in sorted(root.glob("?/*.sample.json")):
        raw = load(path)
        tables = [Table.model_validate(t) for t in raw["tables"]]
        comparison = Comparison.model_validate(raw["comparison"]) if raw["comparison"] else None
        output = bind(raw["answer"], tables, comparison)
        decisions.update(drafts=1, old_omissions=raw["rejected"], new_omissions=output.rejected)
        if output.rejected:
            print(path.parent.name, path.name, output.issues)
    print(decisions)
    # Use the exact first segments previously labelled while blinded. Strip
    # presentation annotations by matching the original text around the slots.
    counts = Counter()
    for k, v in load(root / "results.json")["claims"].items():
        if v["truth"] not in {"supported", "unsupported"}:
            continue
        raw = load(root / v["arm"] / (k.rsplit("-", 1)[0] + ".sample.json"))
        packet = load(root / "blind" / (k + ".claim.json"))["segment"]

        def plain(s: str) -> str:
            return re.sub(r"\[[^\]]+\][%％]?", "[]", s.strip())

        segments = re.split(r"(?<=[。！？!?；;])|(?<=\.)(?=\s+[A-Z])|(?=\n)", raw["answer"])
        (segment,) = [s for s in segments if plain(s) == plain(packet)]
        output = bind(
            segment,
            [Table.model_validate(t) for t in raw["tables"]],
            Comparison.model_validate(raw["comparison"]) if raw["comparison"] else None,
        )
        decision = "reject" if output.rejected or not output.text else "accept"
        counts[(v["truth"], v["decision"], decision)] += 1
        if (decision == "accept") != (v["truth"] == "supported"):
            print(k, v["truth"], decision, output.issues)
    print(counts)


if __name__ == "__main__":
    print("focused", len(SUPPORTED), len(UNSUPPORTED), focused())
    print("1F", evaluate()["errors"])
    print("1G stress", classify()["counts"])
    replay()
