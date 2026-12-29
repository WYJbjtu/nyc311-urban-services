"""Independent checks of matched 311 / ACS levels, directions, ranks and unit semantics."""

from calendar import monthrange
from collections.abc import Callable
from datetime import date
from fractions import Fraction
from pathlib import Path

import pytest

from backend.app.ai import profiles, semantic
from backend.app.ai.decisions import Ask
from backend.app.ai.decomposition import decompose
from backend.app.ai.grounding import bind
from backend.app.ai.metrics import resolve
from backend.app.ai.profiles import AreaRow, Profile, ProfileResult, align_comparisons
from backend.app.ai.semantic import Contrast, InvalidAction, Query, Row, Table
from tests.test_analyst import agent
from tests.test_analyst import synthetic as synthetic
from tests.test_phase2b import acs as acs

BASES = {"BRONX": 100, "BROOKLYN": 1000, "QUEENS": 200}


def panel(month: int, counts: dict[str, int]) -> ProfileResult:
    q = Profile(
        start=f"2025-{month:02}-01",
        end_inclusive=f"2025-{month:02}-{monthrange(2025, month)[1]}",
        boroughs=list(counts),
        denominator="population",
    )
    result = ProfileResult(
        id=f"A{month}",
        query=q,
        edition_sha256="a" * 64,
        rows=[
            AreaRow(
                borough=name,
                label=name,
                geography="County / borough",
                metrics={"population": BASES[name]},
            )
            for name in counts
        ],
    )
    profiles.normalize(result, {(k, date(2025, month, 1)): v for k, v in counts.items()})
    return result


def test_levels_and_signed_change_leaders_depend_on_denominator_not_display_order() -> None:
    before = panel(1, {"BRONX": 20, "BROOKLYN": 100, "QUEENS": 60})
    after = panel(2, {"QUEENS": 20, "BROOKLYN": 160, "BRONX": 30})
    align_comparisons([after, before])
    assert after.baseline_id == "A1" and before.baseline_id is None
    queens, brooklyn, bronx = [r.metrics for r in after.rows]
    assert (bronx["raw_delta"], bronx["rate_delta"], bronx["change_pct"]) == (10, 100, 50)
    assert (bronx["raw_delta_rank"], bronx["rate_delta_rank"]) == (2, 1)
    assert (brooklyn["raw_delta_rank"], brooklyn["rate_delta_rank"]) == (1, 2)
    assert (bronx["raw_rank_move"], bronx["rate_rank_move"], bronx["normalization_shift"]) == (
        1,
        1,
        1,
    )
    assert (queens["raw_rank_move"], queens["rate_rank_move"]) == (-1, -2)
    assert (queens["raw_delta"], queens["rate_delta"]) == (-40, -200)
    comparison = after.public()["comparison"]
    assert comparison["largest_rise_rate_delta"] == ["A2.3"]
    assert comparison["largest_rise_raw_delta"] == ["A2.2"]
    assert comparison["largest_drop_rate_delta"] == ["A2.1"]
    assert comparison["largest_absolute_rate_delta"] == ["A2.1"]
    for profile in (before, after):
        payload = profile.public()
        for row, compact in zip(profile.rows, payload["rows"], strict=True):
            projected = dict(zip(payload["columns"], compact, strict=True))
            assert projected["label"] == row.label
            assert projected["normalization_shift"] == row.metrics["normalization_shift"]
            assert projected["rate"] == row.metrics["rate"]
    assert before.rows[0].metrics["normalization_shift"] == 1
    assert profiles.ProfileResult.model_validate_json(after.model_dump_json()) == after


def test_competition_ranks_and_missing_relative_change_on_zero() -> None:
    before = panel(1, {"BRONX": 0, "BROOKLYN": 10, "QUEENS": 20})
    after = panel(2, {"BRONX": 1, "BROOKLYN": 20, "QUEENS": 20})
    align_comparisons([before, after])
    assert [r.metrics["rate_delta_rank"] for r in after.rows] == [1, 1, 3]
    assert after.rows[0].metrics["change_pct"] is None
    assert after.rows[2].metrics["change_pct"] == 0
    summary = after.public()["comparison"]
    assert summary["largest_rise_rate_delta"] == ["A2.1", "A2.2"]
    assert "largest_drop_rate_delta" not in summary
    # A second plausible baseline is not permission to choose one by position.
    align_comparisons([before, after, before.model_copy(update={"id": "A3"})])
    assert after.baseline_id is None and "rate_delta" not in after.rows[0].metrics


@pytest.mark.parametrize(
    "defect",
    ["scale", "dates", "selection", "edition", "base", "missing", "identity", "exposure"],
)
def test_unmatched_cohorts_do_not_get_paired(defect: str) -> None:
    a = panel(1, {"BRONX": 20, "BROOKLYN": 100})
    b = panel(2, {"BRONX": 30, "BROOKLYN": 160})
    match defect:
        case "scale":
            b.query.scale = 100_000
        case "dates":
            b.query.end_inclusive = "2025-02-25"
        case "selection":
            b.query.categories = ["HEAT/HOT WATER"]
        case "edition":
            b.edition_sha256 = "b" * 64
        case "base":
            b.rows[0].metrics["population"] += 1
        case "missing":
            b.rows.pop()
        case "identity":
            b.rows[1].borough = "BRONX"
        case "exposure":
            b.query.exposure = profiles.Exposure(below=0)
    align_comparisons([a, b])
    assert not any(p.baseline_id or "comparison" in p.public() for p in [a, b])


def test_unassigned_counts_remain_in_city_change_not_named_extremes() -> None:
    q = Query(
        group_by=["borough"],
        start="2025-02-01",
        end_inclusive="2025-02-28",
        baseline={"start": "2025-01-01", "end_inclusive": "2025-01-31"},
    )
    table = Table(id="E1", query=q)
    labels = ["BRONX", "QUEENS", "Unspecified"]
    decompose(
        table,
        [Row(labels=[k], count=n) for k, n in zip(labels, (20, 60, 20), strict=True)],
        [Row(labels=[k], count=n) for k, n in zip(labels, (25, 50, 50), strict=True)],
    )
    assert table.change == 25
    assert table.public()["extremes"]["max_delta"] == ["E1.3"]
    assert table.public()["extremes"]["max_abs_delta"] == ["E1.2"]
    metric = resolve([table], "E1.change")
    assert metric.inputs == ("E1.before_total", "E1.total")
    assert (metric.numerator, metric.denominator, metric.unit) == (25, 100, "percent")
    assert bind("Overall change [E1.change].", [table]).text == "Overall change 25%."
    table.before_total = 0
    assert table.change is None
    with pytest.raises(InvalidAction, match="null"):
        resolve([table], "E1.change")


def test_selection_growth_is_not_the_change_in_its_all_category_denominator() -> None:
    table = Table(
        id="E1",
        query=Query(
            group_by=["category"],
            categories=["Mold"],
            all_categories_base=True,
            start="2025-02-01",
            end_inclusive="2025-02-28",
            baseline={"start": "2025-01-01", "end_inclusive": "2025-01-31"},
        ),
    )
    decompose(
        table,
        [Row(labels=["Mold"], count=10), Row(labels=["Rodent"], count=1)],
        [Row(labels=["Mold"], count=12), Row(labels=["Rodent"], count=12)],
    )
    assert table.change == 20 and table.net == 2
    assert table.rows[0].net == 13 and table.rows[0].share_delta < 0
    assert resolve([table], "E1.net").scope.categories == ("Mold",)
    assert resolve([table], "E1.1.net").scope.categories == ()


def test_unrounded_percentage_points_not_relative_growth() -> None:
    data = Table(id="E1", query=Query(group_by=["borough"]))
    semantic.summarize(data, [Row(labels=["BRONX"], count=1), Row(labels=["QUEENS"], count=2)])
    action = Contrast(before="E1.2", after="E1.1", metric="share")
    result = semantic.contrast(action, [data], "E2")
    delta = resolve([data, result], "E2.1.delta")
    growth = resolve([data, result], "E2.1.change")
    assert delta.unit == "pp" and delta.value == 33.3333
    assert growth.unit == "percent" and growth.value == 100
    assert result.rows[0].ratio == 2


@pytest.mark.anyio
async def test_workspace_publishes_one_aligned_baseline_per_rate_panel(
    acs: Path, synthetic: Callable, monkeypatch: pytest.MonkeyPatch
) -> None:
    def counts(_: object, q: Query, table: Table) -> list[Row]:
        return [Row(labels=["BRONX", q.start], count=20 if q.start == "2025-01-01" else 21)]

    monkeypatch.setattr(semantic, "collect", counts)
    goals = ["normalization", "comparison"]
    service = agent(
        {
            "goals": goals,
            "profiles": [
                {
                    "denominator": "population",
                    "vintage": "acs5_2024",
                    "start": f"2025-0{month}-01",
                    "end_inclusive": f"2025-0{month}-{day}",
                }
                for month, day in ((1, 31), (2, 28))
            ],
        },
        {
            "goals": goals,
            "sources": ["A1", "A2"],
            "answer": "Bronx: [A2.2.rate_delta] more requests per 1,000 people "
            "([A2.2.change_pct]).",
        },
    )
    reply = await service.run(
        Ask(message="Compare borough 311 rates per 1,000 people: January 2025 vs February 2025."),
        synthetic,
    )
    assert [p.baseline_id for p in reply.profiles] == [None, "A1"]
    assert reply.answer.startswith("Bronx: 5 more requests per 1,000 people (5%).")
    assert reply.study_references == ["A2.2.rate_delta", "A2.2.change_pct"]
    assert len(reply.execution.operations) == 2


@pytest.mark.skipif(not semantic.RESEARCH, reason="Enable the verified research image explicitly")
def test_research_311_with_raw_acs_and_direct_grouped_query() -> None:
    from backend.app.ai import acs_store
    from backend.app.db import edition
    from backend.app.db.reader import Reader
    from backend.app.db.research import pool
    from scripts.refresh_acs import filename

    assert edition.research()
    counties = {
        "36005": "BRONX",
        "36047": "BROOKLYN",
        "36061": "MANHATTAN",
        "36081": "QUEENS",
        "36085": "STATEN ISLAND",
        "3651000": "NYC",
    }
    raw = acs_store.annual_snapshot()[0].parent / "raw" / filename("B01003")
    population = {
        counties[k.split("US")[1]]: int(n)
        for k, n, _ in (line.split("|") for line in raw.read_text().splitlines()[1:])
    }
    assert len(population) == 6
    engine = pool()
    try:
        with Reader(engine).snapshot() as c:
            semantic.verify(c)
            independent = c.exec_driver_sql(
                "SELECT CASE WHEN grouping(administrative_area) = 1 THEN 'NYC' "
                "ELSE administrative_area END, year(created_at), count(*) "
                "FROM public.service_requests "
                "WHERE year(created_at) IN (2025,2026) AND month(created_at) <= 11 "
                "GROUP BY GROUPING SETS ((administrative_area, year(created_at)), "
                "(year(created_at)))"
            ).all()
            counts = {(area, year): n for area, year, n in independent}
            panels = []
            for city in (False, True):
                for year in (2025, 2026):
                    q = Profile(
                        citywide=city,
                        denominator="population",
                        start=f"{year}-01-01",
                        end_inclusive=f"{year}-11-30",
                    )
                    panels.append(profiles.analyze(q, f"A{len(panels) + 1}", profiles.counts(c, q)))
    finally:
        engine.dispose()
    align_comparisons(panels)
    for result in (panels[1], panels[3]):
        areas = [r.label for r in result.rows]
        deltas = {a: counts[a, 2026] - counts[a, 2025] for a in areas}
        rates = {a: Fraction(1000 * deltas[a], population[a]) for a in areas}
        for row in result.rows:
            area, m = row.label, row.metrics
            assert m["population"] == population[area]
            assert m["raw_delta"] == deltas[area]
            assert m["rate_delta"] == float(rates[area])
            assert m["change_pct"] == float(Fraction(100 * deltas[area], counts[area, 2025]))
            assert (
                m["raw_delta_rank"] == sorted(deltas.values(), reverse=True).index(deltas[area]) + 1
            )
            assert (
                m["rate_delta_rank"] == sorted(rates.values(), reverse=True).index(rates[area]) + 1
            )
