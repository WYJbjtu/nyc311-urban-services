"""Read-only external oracle for the requested *meaning*, not the model's predicates."""

import os
from collections.abc import Callable

import pytest

from backend.app.ai.decisions import Ask
from backend.app.ai.meaning import constrain, objective, preserve_measure
from backend.app.ai.resources import identifier
from backend.app.ai.semantic import Query, aggregate, verify
from backend.app.db.reader import Reader, create_pool
from evaluation.ai.product_oracle import verify as independent
from tests.test_analyst import agent

pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(
        os.getenv("NYC311_AI_READ_TEST") != "1", reason="requires verified installed edition"
    ),
]


def test_months_not_cumulative_and_independent_net() -> None:
    pool = create_pool()
    try:
        with Reader(pool).snapshot() as c:
            verify(c)
            # No query dates/labels pulled from the engine, direct month split in SQL.
            actual = c.exec_driver_sql("""
                WITH groups AS (
                    SELECT administrative_area,
                      count(*) FILTER (WHERE created_at < '2025-10-01') AS sep,
                      count(*) FILTER (WHERE created_at >= '2025-10-01') AS oct
                    FROM public.service_requests JOIN public.categories USING(category_id)
                    WHERE category_label='HEAT/HOT WATER'
                      AND created_at >= '2025-09-01' AND created_at < '2025-11-01'
                    GROUP BY administrative_area
                ) SELECT *, oct-sep, round((oct-sep)*100.0/sum(oct-sep) OVER (),2)
                  FROM groups ORDER BY oct-sep DESC
            """).all()
            assert [tuple(r[:4]) for r in actual] == [
                ("BRONX", 1160, 10316, 9156),
                ("BROOKLYN", 772, 9182, 8410),
                ("MANHATTAN", 1193, 7828, 6635),
                ("QUEENS", 421, 4232, 3811),
                ("STATEN ISLAND", 51, 300, 249),
            ]
            bad = Query(
                group_by=["borough"],
                categories=["HEAT/HOT WATER", "Non-Residential Heat"],
                baseline={"start": "2025-09-01", "end_inclusive": "2025-09-30"},
                start="2025-09-01",
                end_inclusive="2025-10-31",
            )
            fixed, _ = constrain(
                bad, objective("只看HEAT/HOT WATER，分析九月到十月各区对投诉增量的贡献。")
            )
            t = aggregate(c, fixed, "E1")
            assert (t.before_total, t.total, t.net) == (3597, 31858, 28261)
            assert [(r.labels[0], r.before, r.count, r.delta, r.contribution) for r in t.rows] == [
                (*r[:4], float(r[4])) for r in actual
            ]
            assert t.rows[2].before_share == 33.17 and t.rows[2].share_delta == -8.59
    finally:
        pool.dispose()


def test_persistence_uses_local_quarter_not_share_of_ten_month_category() -> None:
    pool = create_pool()
    try:
        with Reader(pool).snapshot() as c:
            verify(c)
            survey = aggregate(c, Query(group_by=["borough", "category"], top=5), "E1")
            proposed = Query(group_by=["borough", "quarter"], categories=["Illegal Parking"])
            aligned = preserve_measure(proposed, [survey])
            table = aggregate(c, aligned, "E2")
            assert independent(c, table) == len(table.rows)
            for area, expected in [
                ("BRONX", [8.64, 12.39, 11.93]),
                ("BROOKLYN", [22.26, 22.07, 20.64]),
                ("QUEENS", [21.55, 20.78, 20.30]),
            ]:
                assert [r.share for r in table.rows if r.labels[0] == area][:3] == expected
    finally:
        pool.dispose()


@pytest.mark.anyio
async def test_observed_mix_drill_can_choose_a_numerator_without_changing_the_base() -> None:
    # Same functional boundary that failed in measure-2. Fixed actions, real SQL;
    # no provider calls and no claim to have reproduced the suppressed completion.
    pool = create_pool()
    reader = Reader(pool)

    async def snapshot(work: Callable) -> None:
        with reader.snapshot() as c:
            work(c)

    places = ["BROOKLYN", "QUEENS"]
    actions = agent(
        dict(
            goals=["mix"], queries=[dict(group_by=["borough", "category"], top=6, boroughs=places)]
        ),
        dict(answer="Brooklyn [E1.1.share]. Queens [E1.7.share]."),
        dict(
            goals=["geography", "mix", "time"],
            queries=[dict(categories=["Blocked Driveway"], group_by=["borough", "month"])],
        ),
        dict(
            answer="January: Brooklyn [E2.1.share]. Queens [E2.7.share]. "
            "June: Brooklyn [E2.6.share]. Queens [E2.12.share].",
            views=[dict(kind="table", metric="share", source="E2")],
        ),
    )
    identity = dict(session_id=identifier(), conversation_id=identifier())
    try:
        a = await actions.run(
            Ask(
                message="Compare Brooklyn and Queens local issue mix for January through June 2025."
            ),
            snapshot,
            **identity,
        )
        b = await actions.run(
            Ask(
                message="From those results, choose a category and test whether the "
                "local share gap persists month by month.",
                parent=a.parent,
            ),
            snapshot,
            **identity,
        )
        assert b.status == "success" and len(b.evidence) == 1
        t = b.evidence[0]
        q = t.query
        assert q.categories == ["Blocked Driveway"] and q.group_by == [
            "borough",
            "month",
            "category",
        ]
        assert q.boroughs == places and q.end_inclusive == "2025-06-30" and q.all_categories_base
        with reader.snapshot() as c:
            verify(c)
            assert independent(c, t) == 12
        assert sum(r.base for r in t.rows[:6]) == 527322
        assert sum(r.base for r in t.rows[6:]) == 415305
    finally:
        pool.dispose()


def test_projected_paired_shares_keep_both_full_populations() -> None:
    pool = create_pool()
    try:
        with Reader(pool).snapshot() as c:
            verify(c)
            t = aggregate(
                c,
                Query(
                    group_by=["category"],
                    boroughs=["BRONX"],
                    categories=["Noise - Residential", "HEAT/HOT WATER"],
                    all_categories_base=True,
                    baseline={"start": "2025-09-01", "end_inclusive": "2025-09-30"},
                    start="2025-10-01",
                    end_inclusive="2025-10-31",
                ),
                "E1",
            )
            assert independent(c, t) == 2
            heating = next(r for r in t.rows if r.labels == ["HEAT/HOT WATER"])
            assert (heating.before_rank, heating.rank, heating.before_base, heating.base) == (
                9,
                2,
                60231,
                79489,
            )
            assert heating.net != t.net and heating.share_delta == 11.05
            levels = aggregate(c, Query(group_by=["category"], boroughs=["BRONX"], top=3), "E2")
            assert independent(c, levels) == 3
            assert [(r.labels[0], r.share) for r in levels.rows] == [
                ("Noise - Residential", 22.48),
                ("HEAT/HOT WATER", 10.95),
                ("Illegal Parking", 10.67),
            ]
    finally:
        pool.dispose()
