"""Compare real product projections with the independently parsed, scoped HPD oracle."""

import json
import os
from pathlib import Path

import pytest

from backend.app.ai import housing, semantic
from backend.app.ai.housing import Housing
from backend.app.ai.housing_store import edition
from backend.app.db.reader import Reader, create_pool
from backend.app.schemas.geography import DISTRICTS

pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(
        os.getenv("NYC311_AI_READ_TEST") != "1",
        reason="verified local project and independent HPD oracle required",
    ),
]
ORACLE = Path(__file__).resolve().parents[1] / ".local/ai/phase2c/validation/oracle.json"


def test_projections_against_independent_counts_and_acs() -> None:
    ref = json.loads(ORACLE.read_bytes())
    assert ref["sqlite_sha256"] == edition()["sqlite_sha256"]
    expected = ref["areas"]
    visited = set()
    checks = 0
    pool = create_pool()
    try:
        for axis in ([], ["borough"], ["district"]):
            linked = axis != ["district"]
            for group, params in [
                ("all", {}),
                ("heat", {"conditions": ["heat"]}),
                ("hot_water", {"conditions": ["hot_water"]}),
                ("heat_hot_water", {"conditions": ["heat_hot_water"]}),
                ("mold", {"conditions": ["mold"]}),
                ("pests", {"conditions": ["pests"]}),
                ("official_heat_category", {"categories": ["HEAT AND HOT WATER"]}),
                ("class", {}),
                ("notice", {}),
                ("status", {}),
                ("month", {}),
            ]:
                split = group in ("class", "status", "notice", "month")
                if linked and group == "heat_hot_water":
                    params["compare_311"] = ["HEAT/HOT WATER"]
                if axis == ["borough"] and group in ("all", "heat_hot_water"):
                    params["associate"] = (
                        "older_share" if group == "all" else "requests_per_1000_units"
                    )
                # All 59 districts, even for breakdowns larger than the public display page.
                selections = [[]]
                if axis == ["district"] and split:
                    selections = [list(DISTRICTS)[i : i + 12] for i in range(0, len(DISTRICTS), 12)]
                for districts in selections:
                    q = Housing(
                        group_by=axis + ([group] if split else []), districts=districts, **params
                    )
                    totals = None
                    if q.compare_311:
                        with Reader(pool).snapshot() as conn:
                            semantic.verify(conn)
                            totals = housing.counts(conn, q)
                    result = housing.analyze(q, "H1", totals)
                    for row in result.rows:
                        if row.label == "Across boroughs":
                            key = "pre_1960_pct" if group == "all" else "requests_per_1000_units"
                            for name, value in ref["associations"][key].items():
                                assert row.metrics[name] == round(value, 5)
                            continue
                        area = str(row.district or row.borough or "NYC")
                        label = row.group or group
                        assert (area, label) not in visited
                        visited.add((area, label))
                        for name, value in expected[area][label].items():
                            if name == "pre_1960_pct" and area == "NYC":
                                continue  # requested only in the between-borough comparison
                            # The ACS tool divides before scaling; the oracle multiplies first.
                            if name == "pre_1960_pct":
                                assert row.metrics[name] == pytest.approx(value, rel=0, abs=1e-12)
                            else:
                                assert row.metrics.get(name) == value, (area, label, name)
                            checks += 1
                        if split:
                            assert row.metrics["base"] == expected[area]["all"]["violations"]
                            assert (
                                row.metrics["share_pct"]
                                == 100 * row.metrics["violations"] / row.metrics["base"]
                            )
    finally:
        pool.dispose()
    assert visited == {(a, g) for a in expected for g in expected[a]}
    print("Independent checks:", len(visited), "area/groups and", checks, "metrics")


def test_unlinked_and_monthly_311_cohorts() -> None:
    pool = create_pool()
    try:
        q = Housing(
            group_by=["month"], conditions=["heat_hot_water"], compare_311=["HEAT/HOT WATER"]
        )
        with Reader(pool).snapshot() as c:
            semantic.verify(c)
            observations = housing.counts(c, q)
        result = housing.analyze(q, "H1", observations)
        assert sum(r.metrics["requests"] for r in result.rows) == 204100
        assert sum(r.metrics["violations"] for r in result.rows) == 18629
        assert result.rows[-1].metrics["requests"] == 31858
        assert result.rows[-1].metrics["violations"] == 1876
        detail = housing.analyze(Housing(group_by=["detail"]), "H2")
        assert sum(r.metrics["violations"] for r in detail.rows) == 733243
        assert (
            next(
                r.metrics["violations"]
                for r in detail.rows
                if r.group == "VIOLATION WILL BE REINSPECTED"
            )
            == 3262
        )
        assert (
            housing.analyze(
                Housing(orders=["1507"], start="2025-06-01", end_inclusive="2025-06-30"), "H3"
            )
            .rows[0]
            .metrics["violations"]
            == 73380
        )
    finally:
        pool.dispose()
