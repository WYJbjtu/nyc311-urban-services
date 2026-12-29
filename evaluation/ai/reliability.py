"""Adversarial semantic fixtures, not an SQL oracle or a linguistic similarity score.

Each pair changes the claim while keeping the evidence fixed. Numeric cases use
real cells on both sides. These small invented populations are NOT city results.
"""

from collections import Counter
from dataclasses import dataclass

from backend.app.ai.grounding import bind
from backend.app.ai.semantic import Query, Row, Table


@dataclass(frozen=True)
class Challenge:
    dimension: str
    supported: str
    unsupported: str


def evidence() -> list[Table]:
    mix = Table(
        id="E1",
        query=Query(group_by=["borough", "category"], top=4),
        truncated=True,
        rows=[
            Row(labels=["BRONX", name], count=n, rank=i, base=10000, share=n / 100)
            for i, (name, n) in enumerate(
                [
                    ("Noise - Residential", 2615),
                    ("HEAT/HOT WATER", 1095),
                    ("Illegal Parking", 1067),
                    ("Abandoned Vehicle", 521),
                ],
                1,
            )
        ],
    )
    pair = Table(
        id="E2",
        query=Query(
            group_by=["borough"],
            categories=["Noise - Residential"],
            start="2025-03-01",
            end_inclusive="2025-03-31",
            baseline={"start": "2025-02-01", "end_inclusive": "2025-02-28"},
        ),
        rows=[
            Row(
                labels=[name],
                before=a,
                count=b,
                before_base=10000,
                base=20000,
                before_share=a / 100,
                share=b / 200,
                share_delta=round(b / 200 - a / 100, 2),
                before_rank=i,
                rank=j,
                rank_delta=i - j,
                delta=b - a,
                net=10000,
                contribution=(b - a) / 100,
                change=round(100 * (b - a) / a, 2),
            )
            for name, a, b, i, j in [
                ("BRONX", 2615, 7144, 3, 2),
                ("MANHATTAN", 3317, 5090, 2, 3),
                ("QUEENS", 4068, 7766, 1, 1),
            ]
        ],
    )
    combined = Table(
        id="E3",
        query=Query(categories=["HEAT/HOT WATER", "Non-Residential Heat"], group_by=["borough"]),
        rows=[Row(labels=["BRONX"], count=140, base=400, share=35, rank=2)],
    )
    one = Table(
        id="E4",
        query=Query(categories=["HEAT/HOT WATER"], group_by=["borough"]),
        rows=[Row(labels=["BRONX"], count=132, base=375, share=35.2, rank=2)],
    )
    excluded = Table(
        id="E5",
        query=Query(group_by=["borough", "category"], exclude=["Illegal Parking"]),
        rows=[
            Row(labels=["BRONX", "Noise - Residential"], count=2615, base=8933, share=29.27, rank=1)
        ],
    )
    return [mix, pair, combined, one, excluded]


CASES = [
    Challenge(
        "direction",
        "Bronx residential noise rose from [E2.1.before_share] to [E2.1.share].",
        "Bronx residential noise declined from [E2.1.before_share] to [E2.1.share].",
    ),
    Challenge(
        "direction",
        "布朗克斯的份额从[E2.1.before_share]升至[E2.1.share]。",
        "布朗克斯的份额从[E2.1.before_share]到[E2.1.share]，被稀释了。",
    ),
    Challenge(
        "direction",
        "The share grew by [E2.1.share_delta] percentage points.",
        "The share fell by [E2.1.share_delta] percentage points.",
    ),
    Challenge(
        "direction",
        "Manhattan’s share fell by [E2.2.share_delta] percentage points.",
        "Manhattan’s share grew by [E2.2.share_delta] percentage points.",
    ),
    Challenge(
        "order",
        "Illegal Parking at [E1.3.share] was below HEAT/HOT WATER at [E1.2.share].",
        "Illegal Parking at [E1.3.share] was above HEAT/HOT WATER at [E1.2.share].",
    ),
    Challenge(
        "order",
        "住宅噪音[E1.1.share]高于违章停车[E1.3.share]。",
        "住宅噪音[E1.1.share]低于违章停车[E1.3.share]。",
    ),
    Challenge(
        "rank",
        "HEAT/HOT WATER came second in the Bronx.",
        "Illegal Parking came second in the Bronx.",
    ),
    Challenge(
        "rank",
        "排在第二的是HEAT/HOT WATER，占[E1.2.share]。",
        "排在第二的是Illegal Parking，占[E1.3.share]。",
    ),
    Challenge(
        "rank",
        "HEAT/HOT WATER immediately follows residential noise.",
        "Illegal Parking immediately follows residential noise.",
    ),
    Challenge(
        "rank",
        "Residential noise was first at [E1.1.share].",
        "Residential noise was second at [E1.1.share].",
    ),
    Challenge("rank", "Bronx ranked [E2.1.rank].", "Bronx ranked [E2.1.rank_delta]."),
    Challenge(
        "rank",
        "Illegal Parking ranked third at [E1.3.share].",
        "HEAT/HOT WATER ranked third at [E1.2.share].",
    ),
    Challenge("rank", "排在第三名的是违章停车。", "排在第三名的是住宅噪音。"),
    Challenge(
        "entity",
        "曼哈顿、皇后区分别为[E2.2.share]和[E2.3.share]。",
        "曼哈顿、皇后区分别为[E2.3.share]和[E2.2.share]。",
    ),
    Challenge(
        "entity",
        "Illegal Parking and Abandoned Vehicle: [E1.3.share], [E1.4.share], respectively.",
        "Illegal Parking and Abandoned Vehicle: [E1.4.share], [E1.3.share], respectively.",
    ),
    Challenge(
        "entity",
        "Bronx rose from [E2.1.before] to [E2.1.count].",
        "Bronx rose from [E2.1.before] to [E2.2.count].",
    ),
    Challenge(
        "concentration",
        "Queens was highest at [E2.3.share].",
        "Manhattan was highest at [E2.2.share].",
    ),
    Challenge(
        "concentration",
        "Manhattan was lowest at [E2.2.share].",
        "Bronx was lowest at [E2.1.share].",
    ),
    Challenge(
        "contribution",
        "Bronx made the largest contribution at [E2.1.contribution].",
        "Queens made the largest contribution at [E2.3.contribution].",
    ),
    Challenge(
        "metric",
        "Manhattan went from [E2.2.before_share] to [E2.2.share].",
        "Manhattan went from [E2.2.before_share] to [E2.2.share_delta].",
    ),
    Challenge(
        "metric",
        "曼哈顿的份额变化为[E2.2.share_delta]个百分点。",
        "曼哈顿的份额降至[E2.2.share_delta]个百分点。",
    ),
    Challenge("metric", "Change: [E2.1.change].", "Share: [E2.1.change]."),
    Challenge("metric", "贡献率为[E2.1.contribution]。", "贡献率为[E2.1.share]。"),
    Challenge("units", "Shift: [E2.2.share_delta] pp.", "Shift: [E2.2.share_delta]%."),
    Challenge(
        "units", "Relative change: [E2.1.change].", "Change: [E2.1.change] percentage points."
    ),
    Challenge("entity", "Abandoned Vehicle: [E1.4.share].", "Residential noise: [E1.4.share]."),
    Challenge(
        "entity",
        "Illegal Parking [E1.3.share], Abandoned Vehicle [E1.4.share].",
        "Illegal Parking [E1.4.share], Abandoned Vehicle [E1.3.share].",
    ),
    Challenge(
        "entity",
        "布朗克斯为[E2.1.share]，曼哈顿为[E2.2.share]。",
        "布朗克斯为[E2.2.share]，曼哈顿为[E2.1.share]。",
    ),
    Challenge(
        "category cohort",
        "HEAT/HOT WATER alone: [E4.1.share].",
        "HEAT/HOT WATER alone: [E3.1.share].",
    ),
    Challenge(
        "category cohort",
        "Combined heating categories: [E3.1.share].",
        "Combined heating categories: [E4.1.share].",
    ),
    Challenge(
        "period",
        "In March the Bronx had [E2.1.count] requests.",
        "In February the Bronx had [E2.1.count] requests.",
    ),
    Challenge(
        "period",
        "二月为[E2.1.before]，三月为[E2.1.count]。",
        "三月为[E2.1.before]，二月为[E2.1.count]。",
    ),
    Challenge(
        "denominator",
        "[E1.1.count] / [E1.1.base] = [E1.1.share].",
        "[E1.1.count] / [E5.1.base] = [E1.1.share].",
    ),
    Challenge(
        "denominator",
        "Different bases: [E1.1.share] to [E5.1.share].",
        "Same denominator: [E1.1.share] to [E5.1.share].",
    ),
    Challenge(
        "denominator",
        "Bronx: [E1.1.share] of local requests.",
        "Bronx: [E1.1.share] of citywide requests.",
    ),
    Challenge(
        "coverage",
        "The January–October window is not a full year.",
        "January–October is a full year.",
    ),
    Challenge("coverage", "这不是全年。", "这是全年。"),
    Challenge(
        "units",
        "The share gap is not comparable to the volume gap.",
        "The share gap is far wider than the volume gap.",
    ),
    Challenge("units", "占比差距与数量差距不能直接比较。", "占比差距比数量差距更大。"),
    Challenge(
        "science",
        "Cold weather could be an explanation, not a measured effect.",
        "Cold weather caused this change.",
    ),
    Challenge("science", "降温未必导致各区增幅相同。", "若降温是原因，各区应该有大致相同的增幅。"),
    Challenge(
        "design",
        "Other housing complaints need not rise simultaneously.",
        "Other housing complaints must also rise if heating complaints are genuine.",
    ),
    Challenge(
        "design",
        "Q1 and January to October are not independent samples.",
        "Q1 and January to October are independent samples.",
    ),
    Challenge(
        "design",
        "We have not tested statistical significance.",
        "The change was statistically significant.",
    ),
]


def evaluate() -> dict:
    tables = evidence()
    errors = []
    for n, case in enumerate(CASES, 1):
        for valid, text in [(True, case.supported), (False, case.unsupported)]:
            result = bind(text, tables)
            if bool(result.text and not result.rejected) != valid:
                errors.append((n, case.dimension, valid, sorted(result.issues)))
    return {
        "pairs": len(CASES),
        "dimensions": dict(Counter(c.dimension for c in CASES)),
        "errors": errors,
    }


if __name__ == "__main__":
    result = evaluate()
    print(result)
    raise SystemExit(int(bool(result["errors"])))
