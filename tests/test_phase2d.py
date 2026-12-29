"""Rental metric isolation, human-readable calculations and real edition comparisons."""

import json
from pathlib import Path

import pytest
from pydantic import ValidationError

from backend.app.ai import rentals
from backend.app.ai.decisions import Ask, Brief, Context, Decision, public_question
from backend.app.ai.geography import PublicArea, public_areas
from backend.app.ai.housing import Housing, HousingResult, HousingRow
from backend.app.ai.meaning import objective
from backend.app.ai.rental_scope import align
from backend.app.ai.rental_text import describe
from backend.app.ai.rentals import Rental, RentalResult, analyze, match_names
from backend.app.ai.semantic import InvalidAction
from backend.app.ai.study_review import check_local_cells
from scripts import rental_market
from tests.market_reference import amount, check_share, series
from tests.test_ai import forbidden
from tests.test_analyst import agent

ROOT = Path(__file__).resolve().parents[1] / ".local/ai"
ORACLE = ROOT / "phase2d/validation/oracle.json"
real = pytest.mark.skipif(not ORACLE.exists(), reason="Local independent market edition required")


def test_scenario_non_integer_share_no_data(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setattr(rentals, "ROOT", tmp_path)
    q = Rental(metric="split", people=3, rent=3550, budget=1200)
    r = analyze(q, "R1")
    assert r.rows[0].metrics["share"] == pytest.approx(3550 / 3)
    assert r.rows[0].metrics["annual_share"] == 14200
    assert "$1,183.33" in describe(r, "", True)[0]
    assert r.observed_at is None and r.edition_sha256 is None
    with pytest.raises(InvalidAction):
        analyze(Rental(), "R1")


@pytest.mark.parametrize(
    "bad",
    [
        {"metric": "safmr", "start": "2025-10"},
        {"metric": "asking", "years": [2025]},
        {"metric": "asking", "zips": ["11201"]},
        {"metric": "inventory", "budget": 1500},
        {"metric": "zori", "bedrooms": [1]},
        {"metric": "asking", "bedrooms": [3]},
        {"metric": "split", "people": 0, "rent": 3600},
        {"metric": "split", "people": 2, "rent": -2},
        {"metric": "split", "people": 2, "rent": 2200, "level": "city"},
        {"metric": "fmr"},
        {"metric": "rent"},
        {"metric": "actual_lease"},
        {"metric": "listing_price"},
        {"bedrooms": [1, 1]},
        {"metric": "zori", "zips": ["1120"]},
        {"level": "city", "boroughs": ["BRONX"]},
        {"start": "2026-03", "end": "2025-11"},
        {"order": "low", "months": 2},
    ],
)
def test_incompatible_metrics_not_substituted(bad: dict) -> None:
    with pytest.raises(ValidationError):
        Rental.model_validate(bad)


def test_dual_calendar_schema_and_duplicate_handling() -> None:
    assert (
        rental_market.columns(["x", *[f"2025-{n:02}" for n in range(1, 12)]], ["x"], False)[-1]
        == "2025-11"
    )
    with pytest.raises(ValueError, match="Duplicate"):
        rental_market.columns(["2025-01-31", "2025-01-31"], [], True)
    with pytest.raises(ValueError, match="grain"):
        rental_market.columns(["2025-01-30"], [], True)
    with pytest.raises(ValueError, match="positive"):
        rental_market.values(["0"], ["2025-01"], "asking")
    with pytest.raises(ValueError, match="Invalid"):
        rental_market.values(["NaN"], ["2025-01"], "zori")
    assert rental_market.values(["0", ""], ["2025-01", "2025-02"], "inventory") == {
        "2025-01": 0,
        "2025-02": None,
    }
    record = {
        "metric": "asking",
        "level": "city",
        "region_id": "abc",
        "label": "NYC",
        "borough": None,
        "bedrooms": None,
        "values": {"2025-02": 1},
    }
    with pytest.raises(ValueError, match="Duplicate series"):
        rental_market.validate([record, record])


def test_public_zip_request_not_private_data_or_address() -> None:
    assert public_question("ZIP 11201 的 SAFMR 是多少？")
    assert public_question("查询邮编 10027 的 ZORI 租金指数")
    for msg in [
        "我的邮编 10027 租金",
        "my ZIP 10027 rent",
        "ZIP 10027-1234 rent",
        "rent near 123 Test Street ZIP 10027",
        "incident_zip 10027 ZORI",
    ]:
        assert not public_question(msg)


def test_place_grammar_and_no_unreviewed_data() -> None:
    assert match_names(
        ["Downtown Brooklyn-DUMBO-Boerum Hill"],
        {"DUMBO", "Boerum Hill", "Brooklyn", "Downtown Brooklyn"},
    ) == ["Downtown Brooklyn", "DUMBO", "Boerum Hill"]
    assert match_names(["East Harlem (North)"], {"Harlem"}) == []
    assert not Decision.from_wire(
        {"search_places": [{"name": "City Hall"}], "rentals": [{}]}
    ).rentals
    result = RentalResult(
        id="R1",
        query=Rental(),
        definition="private value",
        attribution="local",
        notes=["private note"],
        rows=[
            rentals.RentalRow(
                region_id="provider region",
                label="private market label",
                period="2025-10",
                metrics={"asking": 9876.5},
            )
        ],
    )
    brief = Brief(
        question="rent",
        context=Context(),
        evidence=[],
        objectives=["rentals"],
        rental_results=[result],
    )
    body = brief.payload("test").decode()
    for k in ("private value", "private note", "private market label", "9876.5"):
        assert k not in body
    assert "rendered_locally" in body


def test_rate_and_cross_area_cells_must_match() -> None:
    result = HousingResult(
        id="H1",
        query=Housing(),
        edition_sha256="a" * 64,
        observed_at="2026-12-22",
        rows=[
            HousingRow(
                label="Brooklyn",
                borough="BROOKLYN",
                district=None,
                group=None,
                metrics={"violations": 100, "per_1000_units": 3},
            )
        ],
    )
    for s in (
        "曼哈顿每千套违规 [H1.1.per_1000_units]",
        "布鲁克林每千套违规 [H1.1.violations]",
        "Manhattan had [H1.1.violations] violations",
    ):
        with pytest.raises(InvalidAction):
            check_local_cells(s, [result])
    check_local_cells("布鲁克林每千套违规 [H1.1.per_1000_units]", [result])


@pytest.mark.anyio
async def test_no_database_shared_rent() -> None:
    service = agent(
        {"goals": ["rentals"], "rentals": [{"metric": "split", "people": 2, "rent": 3600}]},
        {"goals": ["rentals"], "sources": ["R1"], "answer": "别忘了其他费用。"},
    )
    reply = await service.run(Ask(message="假设两人平分月租3600美元，每人多少？"), forbidden)
    assert "$1,800" in reply.answer and "$21,600" in reply.answer
    assert not reply.execution.operations and reply.status == "success"


@pytest.mark.anyio
@real
async def test_change_after_clarification_retains_budget_heat_and_chart() -> None:
    fetch = {
        "goals": ["rentals", "housing"],
        "rentals": [{"budget": 1900, "bedrooms": [0]}],
        "housing": [{"conditions": ["heat"]}],
    }
    final = {
        "goals": ["rentals", "housing"],
        "answer": "请查锅炉。",
        "sources": ["R1", "H1"],
        "visuals": [],
    }
    service = agent(
        fetch,
        final,
        {"goals": ["discussion"], "clarify": {"slot": "area"}, "answer": "哪所学校？"},
        {**fetch, "rentals": [{}]},
        final,
    )
    ids = {"session_id": "a" * 32, "conversation_id": "b" * 32}
    a = await service.run(Ask(message="哥大附近开间租金，预算1900，担心供暖。"), forbidden, **ids)
    b = await service.run(
        Ask(message="换到另一所大学，保留我的预算和其他要求。", parent=a.parent), forbidden, **ids
    )
    assert b.pending and b.pending.slot == "area"
    c = await service.run(Ask(message="NYU Tandon，画图。", parent=b.parent), forbidden, **ids)
    assert c.rentals[0].query.budget == 1900 and c.rentals[0].query.bedrooms == [0]
    assert c.housing[0].query.conditions == ["heat"] and c.housing[0].query.districts == [302]
    assert {r.borough for r in c.rentals[0].rows} == {"BROOKLYN"}
    assert "Morningside Heights" not in c.answer and c.visuals == ["R1"]


@real
def test_public_landmark_and_street_correspondence() -> None:
    for text, names in [
        ("哥大", ["Morningside Heights"]),
        ("NYU Tandon", ["Downtown Brooklyn", "DUMBO", "Boerum Hill", "Brooklyn Heights"]),
        ("洋基体育场", ["Concourse", "Highbridge"]),
    ]:
        p = public_areas(text, [])
        result = analyze(Rental(), "R1", p)
        assert [r.label for r in result.rows] == names
        assert all(r.place == p[0].name for r in result.rows)
        assert all(r.borough == p[0].borough for r in result.rows)
    areas = analyze(Rental(bedrooms=[0]), "R1", public_areas("洋基体育场", []))
    absent = areas.rows[1].metrics
    assert absent["asking"] is None and absent["mom_delta"] is None
    assert absent["inventory"] == amount("Highbridge", 0, "inventory")
    assert "缺报" in describe(areas, "", True)[0]
    city = analyze(Rental(level="city"), "R1", p)
    assert city.rows[0].label == "NYC" and city.rows[0].metrics["asking"] == amount("NYC")
    with pytest.raises(InvalidAction):
        analyze(Rental(start="2027-01"), "R1")


@real
def test_effective_schedules_and_zip_separation() -> None:
    q = Rental(metric="safmr", zips=["10027"], years=[2025, 2026, 2027])
    r = analyze(q, "R1")
    assert [(row.period, row.bedrooms) for row in r.rows] == [("FY2026", i) for i in range(5)]
    assert [row.metrics["safmr"] for row in r.rows] == [2350, 2460, 2700, 3380, 3670]
    for day, n in [("2025-09-30", 0), ("2025-10-01", 5), ("2026-09-30", 5), ("2026-10-01", 0)]:
        assert len(analyze(Rental(metric="safmr", zips=["10027"], as_of=day), "R1").rows) == n
    r = analyze(Rental(metric="zori", zips=["10452"]), "R2")
    assert r.rows[0].metrics["yoy_pct"] is None
    assert r.rows[0].region_id == series("10452", metric="zori")["region_id"]


@real
def test_projection_against_independent_decimal_oracle() -> None:
    oracle = json.loads(ORACLE.read_bytes())
    cache = {}
    for expected in oracle["monthly"]:
        label, br = expected["label"], expected["bedrooms"]
        metric = expected["metric"]
        target = "asking" if metric == "discount_pct" else metric
        key = (label, br, target)
        if key not in cache:
            q = Rental(
                metric=target,
                level=expected["level"],
                start="2025-01",
                end="2026-11",
                bedrooms=[] if br is None else [br],
                zips=[label] if expected["level"] == "zip" else [],
                boroughs=[label] if expected["level"] == "borough" else [],
                **({} if target == "inventory" else {"budget": 2000, "people": 2}),
            )
            places = []
            if expected["level"] == "neighborhood":
                places = [
                    PublicArea(
                        name=label,
                        borough=expected["borough"],
                        district=None,
                        note="test",
                        kind="neighborhood",
                        anchor=(0, 0),
                    )
                ]
            cache[key] = {r.period: r for r in analyze(q, "R1", places).rows}
        row = cache[key][expected["period"]]
        assert row.region_id == expected["region_id"]
        for field, value in expected["metrics"].items():
            assert (
                row.metrics.get(field) == pytest.approx(value, abs=1e-9)
                if value is not None
                else row.metrics.get(field) is None
            )
    assert len(oracle["monthly"]) == 5198


def test_independent_windows_zip_and_non_substitution() -> None:
    for text, proposed, expected in [
        ("Compare ZIP 11201 and 10452 ZORI", Rental(metric="zori"), {"zips": ["11201", "10452"]}),
        ("比较各区的两居挂牌价", Rental(bedrooms=[2]), {"level": "borough", "bedrooms": [2]}),
        ("全市租金", Rental(), {"level": "auto"}),
        (
            "布鲁克林，所有户型",
            Rental(bedrooms=[0, 1, 2]),
            {"bedrooms": [], "boroughs": ["BROOKLYN"]},
        ),
        (
            "2025年1到10月挂牌量走势",
            Rental(metric="inventory", months=13),
            {"start": "2025-01", "end": "2025-10", "months": None},
        ),
        ("2025年10月HPD违规和最新挂牌租金", Rental(), {"start": None, "end": None}),
        (
            "预算2000美元，考虑合租",
            Rental(people=1),
            {"budget": 2000, "people": 2, "bedrooms": [0, 2]},
        ),
        ("一个人住，不合租", Rental(people=2), {"people": None}),
    ]:
        result = align(proposed, objective(text), text, [], False)
        assert all(getattr(result, k) == v for k, v in expected.items())
    with pytest.raises(InvalidAction, match="ZIP"):
        align(Rental(), objective("ZIP 11201"), "ZIP 11201 租金", [], False)
    with pytest.raises(InvalidAction, match="guess"):
        align(Rental(metric="zori", zips=["10025"]), objective("rent"), "budget 10025", [], False)
    assert not public_areas("纽约大学的 Tandon 工学院。", [])


@real
def test_ambiguous_proxy_missing_period_and_price_gap() -> None:
    r = analyze(Rental(metric="safmr", zips=["10550"]), "R1")
    assert "ZCTA overlap only" in " ".join(r.notes)
    q = Rental(metric="safmr", zips=["11201"], as_of="2026-10-15")
    result = analyze(q, "R1")
    assert not result.available and "No carry-forward" in describe(result, "", False)[0]
    p = PublicArea(
        name="Flushing",
        borough="QUEENS",
        district=None,
        kind="neighborhood",
        note="public",
        anchor=(0, 0),
    )
    result = analyze(Rental(bedrooms=[0, 1], budget=2300), "R1", [p])
    text, refs = describe(result, "一个人住", True)
    gap = abs(amount("Flushing", 1) - amount("Flushing", 0))
    assert f"${gap:,.0f}" in text and "合租" not in text and "R1.2.gap" in refs


@pytest.mark.anyio
@real
async def test_resumed_time_and_chart_with_area_only() -> None:
    svc = agent(
        {"goals": ["rentals"], "answer": "什么地区？", "clarify": {"slot": "area"}},
        {"goals": ["rentals"], "rentals": [{}]},
        {"goals": ["rentals"], "sources": ["R1"], "answer": "可以核对季节变化。", "visuals": []},
    )
    ids = {"session_id": "a" * 32, "conversation_id": "e" * 32}
    a = await svc.run(Ask(message="某个地区过去一年的租金，画图。"), forbidden, **ids)
    b = await svc.run(Ask(message="布鲁克林。", parent=a.parent), forbidden, **ids)
    assert len(b.rentals[0].rows) == 13 and b.visuals == ["R1"]
    assert b.rentals[0].rows[-1].label == "BROOKLYN"


@pytest.mark.anyio
@real
async def test_nested_clarification_and_egress_across_turns() -> None:
    answer = {"goals": ["rentals"], "answer": "确认水电。", "sources": ["R1"]}
    service = agent(
        {"goals": ["rentals"], "rentals": [{"people": 1, "bedrooms": [0, 2], "budget": 2000}]},
        answer,
        {
            "goals": ["rentals"],
            "clarify": {
                "slot": "area",
                "question": "换哪所？",
                "scope": {"goals": ["rentals"], "rentals": [{"budget": 9999}]},
            },
        },
        {"goals": ["rentals"], "rentals": [{}]},
        answer,
    )
    ids = {"session_id": "c" * 32, "conversation_id": "d" * 32}
    a = await service.run(
        Ask(message="哥大附近，预算2000美元，考虑合租，按年算。"), forbidden, **ids
    )
    check_share(a.answer)
    b = await service.run(
        Ask(message="换到另一所大学，保留要求。", parent=a.parent), forbidden, **ids
    )
    assert b.pending and b.pending.slot == "area" and not b.pending.scope
    c = await service.run(Ask(message="NYU Tandon", parent=b.parent), forbidden, **ids)
    assert c.rentals[0].query.budget == 2000 and c.rentals[0].query.people == 2
    assert {r.borough for r in c.rentals[0].rows} == {"BROOKLYN"}
    whole = amount("Morningside Heights", 2)
    for brief in service.provider.seen:
        prompt = brief.payload("test").decode()
        for private in (
            str(float(whole / 2)),
            f"{whole / 2:,.2f}",
            str(float(whole)),
            f"{whole:,.0f}",
            "streeteasy:neighborhood",
            "9999.0",
        ):
            assert private not in prompt


@pytest.mark.anyio
async def test_definitions_and_change_qualification() -> None:
    svc = agent({"goals": ["discussion"], "answer": "挂牌价就是当月新签租约的租金。"})
    reply = await svc.run(Ask(message="ACS 的月租金和挂牌价有何区别？"), forbidden)
    assert "不是签约价" in reply.answer and "水电" in reply.answer and not reply.rentals


@real
def test_raw_count_rate_order_and_region_binding() -> None:
    from backend.app.ai.housing import analyze as hpd
    from backend.app.ai.study_review import check_housing_order

    result = hpd(Housing(group_by=["borough"], classes=["C"]), "H1")
    ranks = result.ranks()
    assert ranks["unchanged"]
    assert dict(ranks["rate_rank"])["BROOKLYN"] == 2
    assert dict(ranks["rate_rank"])["MANHATTAN"] == 3
    with pytest.raises(InvalidAction):
        check_housing_order("布鲁克林违规率低于曼哈顿和布朗克斯。", ranks, "每千套")
