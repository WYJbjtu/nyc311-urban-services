"""Synthetic local joins. Never use real commercial amounts in fixtures or assertion output."""

from copy import deepcopy

import pytest
from pydantic import ValidationError

from backend.app.ai import area_comparison as areas
from backend.app.ai import rent_geo, rentals, semantic, temporal
from backend.app.schemas.map_layers import MapLayer, MapQuery, MapRow
from backend.app.services import map_layers


def plan(*names: str) -> dict:
    endpoint = dict(id="place:destination", name="Destination", mode="place", lon=-74, lat=40.8)
    rows = []
    for i, name in enumerate(names):
        rows.append(
            dict(
                area=name,
                origin=dict(
                    endpoint,
                    mode="subway",
                    id=f"subway:{i}",
                    name=f"Stop {i}",
                    area=name,
                    borough="MANHATTAN",
                    district=109,
                ),
                routes=["1"],
                samples=[39, 38, 40 + i],
                min=38,
                median=39,
                max=40 + i,
                transfers=1,
                within=i == 0,
                sample_routes=[["1"], ["1"], ["1"]],
                sample_walk_min=[3, 4, 5],
                sample_wait_min=[2, 1, 0],
                sample_transfers=[0, 1, 0],
                boardings=[],
            )
        )
    return dict(destination=endpoint, checked=33, rows=rows, complete_samples=30)


@pytest.fixture(autouse=True)
def windows(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        temporal,
        "source_windows",
        lambda: {
            "311": {"first": "2025-01-01", "complete_through": "2026-12-21"},
            "hpd": {
                "first": "2025-01-02",
                "scoped_from": "2025-01-01",
                "complete_through": "2026-10-31",
            },
            "streeteasy": {"complete_through": "2026-09-30"},
        },
    )


def market(name: str, bedrooms: int | None, price: float | None, **kwargs: str) -> dict:
    return {
        "metric": "asking",
        "level": "neighborhood",
        "label": name,
        "borough": "MANHATTAN",
        "bedrooms": bedrooms,
        "values": {"2026-09": price},
        **kwargs,
    }


def test_exact_identity_and_no_silent_fallback(monkeypatch: pytest.MonkeyPatch) -> None:
    raw = plan("A (East)", "A-B", "B", "C", "D", "E")
    original = deepcopy(raw)
    rows = [
        market("A", 1, 1200),
        market("A", 1, 800, borough="QUEENS"),
        market("A-B", 2, 1800),
        market("B", 1, None),
        market("C", 1, 1500, level="borough"),
        market("D", 1, 1599),
        market("D", 1, 1500),
        market("E", 1, 1600),
    ]
    monkeypatch.setattr(rentals, "edition", lambda key: ({}, rows))
    r = areas.analyze(raw, areas.Criteria(budget=1200, bedrooms=[1]), None)
    assert raw == original and r.checked == 33 and r.complete_samples == 30
    assert [x.origin.id for x in r.rows] == [f"subway:{i}" for i in range(6)]
    assert r.rows[0].within and not r.rows[-1].within
    assert [x.offers[0].asking for x in r.rows] == [1200, None, None, None, None, 1600]
    assert [x.offers[0].status for x in r.rows] == ["within"] + ["unknown"] * 4 + ["over"]
    assert r.rows[0].offers[0].gap == 0
    assert r.rows[-1].offers[0].gap == 400
    assert "1600" not in repr(r) and "offers=" not in repr(r)
    assert not r.missing
    for criteria in [
        areas.Criteria(rent=True, bedrooms=[4]),
        areas.Criteria(rent=True, month="2025-09"),
    ]:
        missing = areas.analyze(raw, criteria, None)
        assert missing.missing == ["rent"]
        assert all(row.offers[0].status == "unknown" for row in missing.rows)


def test_personal_or_household_and_solo_scenario(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        rentals, "edition", lambda key: ({}, [market("A", 0, 1100), market("A", 2, 3000.01)])
    )
    q = areas.Criteria(budget=1000, people=3, solo=True, soft_budget=True)
    solo, shared = areas.analyze(plan("A"), q, None).rows[0].offers
    assert (solo.bedrooms, solo.share, solo.people, solo.gap) == (0, 1100, 1, 100)
    assert (shared.bedrooms, shared.people, shared.share) == (2, 3, pytest.approx(3000.01 / 3))
    assert shared.status == "over" and shared.gap == pytest.approx(1 / 300)
    group = areas.Criteria(budget=3000, people=3, budget_basis="household")
    offer = areas.analyze(plan("A"), group, None).rows[0].offers[0]
    assert (offer.status, offer.gap, offer.share) == ("over", 0.01, shared.share)
    no_limit = areas.analyze(plan("A"), areas.Criteria(rent=True, bedrooms=[2]), None)
    assert no_limit.rows[0].offers[0].status == "unpriced"


def test_explicit_stop_is_not_a_market(monkeypatch: pytest.MonkeyPatch) -> None:
    raw = plan("Stop 0")
    del raw["rows"][0]["origin"]["area"]
    monkeypatch.setattr(
        rentals,
        "edition",
        lambda key: ({}, [market("Stop 0", None, 1000), market("Area", None, 900)]),
    )
    q = areas.Criteria(rent=True)
    monkeypatch.setattr(rent_geo, "_contexts", lambda *args, **kwargs: ["Area", "Other"])
    assert areas.analyze(raw, q, None).missing == ["rent"]
    monkeypatch.setattr(rent_geo, "_contexts", lambda *args, **kwargs: ["Area"])
    candidate = areas.analyze(raw, q, None).rows[0]
    assert candidate.offers[0].market == candidate.area == "Area"
    assert candidate.origin.name == "Stop 0" and raw["rows"][0]["area"] == "Stop 0"
    monkeypatch.setattr(rentals, "edition", lambda key: ({}, []))
    assert areas.analyze(raw, q, None).rows[0].area == "Area"


def test_batching_identity_date_alignment_and_partial_sources(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    queries: list[semantic.Query] = []
    notices: list[MapQuery] = []

    def collect(c: object, q: semantic.Query, table: semantic.Table) -> list[semantic.Row]:
        queries.append(q)
        if not q.categories:
            return [semantic.Row(labels=["109"], count=110)]
        return [
            semantic.Row(labels=["109", name], count=n)
            for name, n in [("HEAT/HOT WATER", 8), ("Heat/Hot Water", 5)]
            if name in q.categories
        ]

    def observed(q: MapQuery) -> MapLayer:
        notices.append(q)
        return MapLayer(
            source="sample",
            unit="per 100",
            notes=[],
            rows=[
                MapRow(code="109", name="D9", borough="MANHATTAN", value=5.5 if q.category else 12)
            ],
        )

    def missing(key: str) -> tuple:
        raise semantic.InvalidAction("unavailable")

    monkeypatch.setattr(
        semantic,
        "CATEGORIES",
        ["HEAT/HOT WATER", "Heat/Hot Water", "Noise - Residential", "Non-Residential Heat"],
    )
    monkeypatch.setattr(semantic, "collect", collect)
    monkeypatch.setattr(map_layers, "notices", observed)
    monkeypatch.setattr(rentals, "edition", missing)
    raw = plan("A", "B", "C", "D")
    raw["rows"][2]["origin"]["borough"] = "QUEENS"  # Invalid borough / district pair.
    raw["rows"][3]["origin"]["district"] = 105  # No observations.
    q = areas.Criteria(noise=True, heat=True, heat_requests=True, maintenance=True, rent=True)
    r = areas.analyze(raw, q, None)
    assert (r.start, r.end, r.month, r.missing) == ("2025-11-01", "2026-10-31", "2026-09", ["rent"])
    assert len(queries) == len(notices) == 2
    assert all(q.districts == [105, 109] for q in queries)
    assert all((q.start, q.end_inclusive) == (r.start, r.end) for q in queries)
    assert all((str(q.start), str(q.end)) == (r.start, r.end) for q in notices)
    assert [q.category for q in notices] == ["HEAT AND HOT WATER", None]
    for row in r.rows[:2]:
        assert (row.requests, row.noise, row.heat_requests, row.heat, row.maintenance) == (
            110,
            0,
            13,
            5.5,
            12,
        )
    assert all(
        row.noise is row.requests is row.heat_requests is row.heat is row.maintenance is None
        for row in r.rows[2:]
    )
    late = areas.analyze(
        raw, areas.Criteria(noise=True, heat=True, start="2026-11-01", end="2026-11-30"), None
    )
    assert late.missing == ["heat"] and late.rows[0].noise == 0 and len(notices) == 2
    only = areas.analyze(raw, areas.Criteria(noise=True), None)
    assert (only.start, only.end) == ("2025-12-01", "2026-11-30")
    monkeypatch.setattr(semantic, "CATEGORIES", ["Noise - Residential"])
    partial = areas.analyze(raw, areas.Criteria(noise=True, heat_requests=True), None)
    assert partial.missing == ["heat_requests"]
    assert partial.rows[0].noise == 0 and partial.rows[0].heat_requests is None


def test_reject_partial_coverage_and_bad_denominators(monkeypatch: pytest.MonkeyPatch) -> None:
    def collect(c: object, q: semantic.Query, table: semantic.Table) -> list[semantic.Row]:
        if q.categories:
            table.coverage = "partial" if provisional else "complete"
            return [semantic.Row(labels=["109", "Noise - Residential"], count=21)]
        return [semantic.Row(labels=["109"], count=20)]

    monkeypatch.setattr(semantic, "collect", collect)
    provisional = True
    result = areas.analyze(plan("Area"), areas.Criteria(noise=True), None)
    assert result.missing == ["noise"] and result.rows[0].noise is None
    provisional = False
    with pytest.raises(semantic.Unverified):
        areas.analyze(plan("Area"), areas.Criteria(noise=True), None)
    future = areas.analyze(plan("Area"), areas.Criteria(noise=True, start="2027-03-01"), None)
    assert future.missing == ["noise"] and future.start is future.end is None


def test_no_sources_selected_and_no_research_calls(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(temporal, "source_windows", lambda: pytest.fail("unexpected read"))
    r = areas.analyze(plan("A"), areas.Criteria(), None)
    assert r.rows[0].sample_wait_min == [2, 1, 0] and not r.rows[0].offers
    assert not areas.analyze(plan(), areas.Criteria(rent=True), None).rows


@pytest.mark.parametrize(
    "patch",
    [
        dict(people=0),
        dict(people=True),
        dict(budget=-1),
        dict(bedrooms=[0, 0]),
        dict(start="2026-02-29"),
        dict(start="2026-01-02", end="2026-01-01"),
        dict(month="2026-15"),
        dict(asking=1100),
    ],
)
def test_only_valid_user_selectors(patch: dict) -> None:
    with pytest.raises(ValidationError):
        areas.Criteria(**patch)
