"""Exploratory, post-freeze claim stress test. Not trial turns or training targets.

The 1F synthetic E2 has three exhaustive, disjoint areas: 10k -> 20k.
Old counts (2615,3317,4068); new (7144,5090,7766). Deltas 4529,1773,
3698. All positive; gains in the Bronx and Queens sum to 8227, not 10000.
E1 is a truncated within-Bronx category ranking. None of these are NYC facts.
"""

from collections import Counter

from backend.app.ai.grounding import bind
from evaluation.ai.reliability import Challenge, evidence

PAIRS = [
    Challenge(
        "signs", "All three borough counts increased.", "One borough partially offset the gains."
    ),
    Challenge(
        "net",
        "The Bronx and Queens together contributed less than the net increase.",
        "The Bronx and Queens together contributed more than the net increase.",
    ),
    Challenge("net", "曼哈顿的增量为[E2.2.delta]。", "曼哈顿的增量为[E2.2.net]。"),
    Challenge(
        "base",
        "Bronx share of the gain was [E2.1.contribution].",
        "Bronx share of the gain was [E2.1.share].",
    ),
    Challenge(
        "level",
        "Queens had the highest count, [E2.3.count].",
        "Queens had the lowest count, [E2.3.count].",
    ),
    Challenge(
        "direction",
        "Manhattan gained reports but lost share.",
        "Manhattan gained reports and gained share.",
    ),
    Challenge(
        "points",
        "The Bronx rose from 26.15% to 35.72%, up 9.57 percentage points.",
        "The Bronx rose from 26.15% to 35.72%, up 9.57 percent.",
    ),
    Challenge(
        "movement",
        "Bronx ended in second place, one place higher than before.",
        "Bronx ended in second place, one place lower than before.",
    ),
    Challenge(
        "ranking",
        "By count in March: Queens, Bronx, Manhattan.",
        "By count in March: Queens, Manhattan, Bronx.",
    ),
    Challenge(
        "ranking", "The Bronx went from rank 3 to rank 2.", "The Bronx went from rank 2 to rank 3."
    ),
    Challenge(
        "rank vs gain",
        "Queens still led in volume, not in absolute growth.",
        "Queens still led in both volume and absolute growth.",
    ),
    Challenge(
        "runner-up",
        "The runner-up category is HEAT/HOT WATER.",
        "The runner-up category is Illegal Parking.",
    ),
    Challenge(
        "label",
        "Abandoned Vehicle accounted for [E1.4.share].",
        "Blocked Driveway accounted for [E1.4.share].",
    ),
    Challenge(
        "filter",
        "After excluding Illegal Parking, residential noise was [E5.1.share].",
        "After excluding Illegal Parking, residential noise was [E1.1.share].",
    ),
    Challenge(
        "truncation",
        "A category outside this top four might have nonzero reports.",
        "Every category outside this top four had zero reports.",
    ),
    Challenge(
        "day counts",
        "February 2025 had 28 days and March had 31 days.",
        "February 2025 had 31 days and March had 28 days.",
    ),
    Challenge(
        "rates", "The Bronx count more than doubled.", "The Manhattan count more than doubled."
    ),
    Challenge(
        "uncertainty",
        "The increase alone cannot establish a causal effect.",
        "The increase alone establishes a causal effect.",
    ),
    Challenge(
        "replication",
        "Disjoint months may still be correlated.",
        "Disjoint months guarantee statistical independence.",
    ),
    Challenge("exposure", "降温是一种假说，尚未在此测量。", "这里的气温观测完全证实了降温假说。"),
]


def classify() -> dict:
    counts = Counter()
    outcomes = []
    for i, case in enumerate(PAIRS, 1):
        for label in ("supported", "unsupported"):
            claim = getattr(case, label)
            result = bind(claim, evidence())
            decision = "accept" if result.text and not result.rejected else "reject"
            counts[f"{label}_{decision}"] += 1
            outcomes.append(
                dict(
                    pair=i,
                    dimension=case.dimension,
                    label=label,
                    claim=claim,
                    decision=decision,
                    issues=sorted(result.issues),
                )
            )
    return dict(counts=counts, cases=outcomes)


if __name__ == "__main__":
    import json

    print(json.dumps(classify(), ensure_ascii=False, indent=2))
