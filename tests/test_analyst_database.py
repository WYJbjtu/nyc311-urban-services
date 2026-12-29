"""No database fixture, setup or writes. The research Reader and opt-in flag only."""

import os

import pytest

from backend.app.ai.semantic import InvalidAction, Query, aggregate, verify
from backend.app.db.reader import Reader, create_pool
from evaluation.ai.product_oracle import verify as independent

pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(
        os.getenv("NYC311_AI_READ_TEST") != "1", reason="requires verified installed edition"
    ),
]


def test_semantic_cube_and_isolation() -> None:
    pool = create_pool()
    try:
        with Reader(pool).snapshot() as c:
            verify(c)
            assert c.exec_driver_sql("SELECT current_user").scalar_one() == "pg_read_all_data"
            t = aggregate(c, Query(categories=["HEAT/HOT WATER"], group_by=["month"]), "E1")
            assert t.total == 204100 and independent(c, t) == 10
            assert t.rows[9].change == 785.68 and t.rows[0].rank == 1 and t.rows[7].rank == 10
            assert t.rows[9].delta == 28261
            for query in [
                Query(
                    group_by=["borough", "category"],
                    top=3,
                    exclude=["Illegal Parking", "Blocked Driveway"],
                    boroughs=["QUEENS", "BROOKLYN"],
                ),
                Query(
                    group_by=["borough", "category"],
                    categories=["HEAT/HOT WATER", "Non-Residential Heat"],
                    all_categories_base=True,
                ),
                Query(group_by=["quarter", "agency", "borough"], agencies=["DSNY", "DOT"]),
                Query(group_by=["district"], districts=[204, 503], closure=True),
                Query(start="2024-12-01", end_inclusive="2024-12-31"),
                Query(start="2023-12-01", end_inclusive="2023-12-31"),
                Query(
                    start="2025-01-01",
                    end_inclusive="2025-01-01",
                    categories=["Noise - House of Worship"],
                    districts=[503],
                ),
            ]:
                table = aggregate(c, query, "E2")
                assert independent(c, table) == len(table.rows)
        with Reader(pool).snapshot() as c:
            assert c.exec_driver_sql("SELECT current_user=session_user").scalar_one()
    finally:
        pool.dispose()


def test_paired_alignment_distribution_and_partial_guard() -> None:
    pool = create_pool()
    try:
        with Reader(pool).snapshot() as c:
            verify(c)
            parameters = dict(
                start="2025-02-01",
                end_inclusive="2025-02-28",
                baseline={"start": "2025-01-01", "end_inclusive": "2025-01-31"},
            )
            t = aggregate(c, Query(**parameters, group_by=["category"], top=4), "E1")
            assert (t.before_total, t.total, t.rows[0].net) == (348241, 255420, -92821)
            assert t.rows[0].contribution == 47.29 and t.rows[0].rank_delta == -2
            assert independent(c, t) == 4
            for query in [
                Query(
                    **parameters,
                    group_by=["borough", "category"],
                    boroughs=["QUEENS", "BRONX"],
                    exclude=["Illegal Parking"],
                    order="share_shift",
                    leaders=8,
                    top=5,
                ),
                Query(**parameters, group_by=["agency"], order="rank_shift"),
                Query(group_by=["weekday"], agencies=["DSNY"], closure=True),
                Query(
                    start="2025-02-12",
                    end_inclusive="2025-04-16",
                    group_by=["borough", "month"],
                    categories=["Rodent"],
                ),
            ]:
                t = aggregate(c, query, "E2")
                assert independent(c, t) == len(t.rows) > 0
            with pytest.raises(InvalidAction):
                aggregate(
                    c,
                    Query(
                        **{
                            **parameters,
                            "baseline": {"start": "2024-12-01", "end_inclusive": "2024-12-31"},
                        },
                        group_by=["agency"],
                    ),
                    "E3",
                )
            assert c.exec_driver_sql("SHOW transaction_read_only").scalar_one() == "on"
    finally:
        pool.dispose()
