"""Closed, synthetic multi-source checks. No network or 311 database is required."""

import hashlib
import json
import sqlite3
from collections.abc import Callable
from contextlib import closing
from datetime import date
from pathlib import Path

import pytest
from pydantic import ValidationError

from backend.app.ai import acs_geography, profiles, semantic, weather
from backend.app.ai.acs_metrics import GROUPS, MEASURES, combine, project, proportion
from backend.app.ai.acs_store import FINGERPRINT
from backend.app.ai.area_context import title
from backend.app.ai.datasets import Facts, Point, Series, Station, Study, StudyResult
from backend.app.ai.decisions import Ask, Brief, Context, Decision
from backend.app.ai.geography import public_areas
from backend.app.ai.meaning import Objective, constrain, objective
from backend.app.ai.places import bare_place_followup
from backend.app.ai.privacy import public_question
from backend.app.ai.profiles import GEOIDS, Profile, analyze
from backend.app.ai.semantic import InvalidAction, Query, Row, Unverified
from backend.app.ai.study_review import study_text
from tests.test_analyst import agent
from tests.test_analyst import synthetic as synthetic


@pytest.fixture
def acs(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    store = tmp_path / "accepted.sqlite"
    monkeypatch.setattr(profiles, "STORE", store)
    ids = [*GEOIDS.values(), "36005000100", "36005000200"]
    monkeypatch.setattr(acs_geography, "cdta_for_district", lambda _: ("CDTA test", ids[-2:]))
    with closing(sqlite3.connect(store)) as db:
        db.execute(
            "create table estimates(geoid text, variable text, estimate integer, moe integer)"
        )
        for i, geo in enumerate(ids, 1):
            values = {
                "B01003_001": (100 * i, None),
                "B25001_001": (50 * i, 4),
                "B25002_002": (10 * i, 3),
                "B25064_001": (1500 + i, 10),
                "B25034_001": (50 * i, 4),
                "B25034_009": (5 * i, 2),
                "B25034_010": (4, 3),
                "B25034_011": (1, 1),
            }
            db.executemany(
                "insert into estimates values (?,?,?,?)", [(geo, k, *v) for k, v in values.items()]
            )
        db.commit()
    store.with_suffix(".json").write_text(
        json.dumps(
            dict(
                sqlite_sha256=hashlib.sha256(store.read_bytes()).hexdigest(),
                period=["2020-01-01", "2024-12-31"],
                source_fingerprint=FINGERPRINT,
                confidence=0.9,
            )
        )
    )
    return store


def test_denominators_medians_and_moe() -> None:
    assert combine([(3, 4), (6, 3)]) == (9, 5)
    assert combine([(None, None), (3, 5)]) == (None, None)
    assert combine([(1, None), (3, 5)]) == (4, None)
    assert proportion((1, 1), (2, 4)) == pytest.approx((50, 50 * 5**0.5))
    assert proportion((1, None), (5, 2)) == (20, None)
    assert proportion((0, 0), (0, 3)) == (None, None)
    with pytest.raises(Unverified):
        proportion((12, 1), (10, 3))
    for measure in ("rent", "income"):
        with pytest.raises(Unverified):
            project({"36005": {}, "36061": {}}, [measure])
    data = {"36005": {f"B25070_{i:03}": (i, 1) for i in range(1, 12)}}
    result = project(data, ["burden_share"])
    assert result["burden_share_num"] == 34 and result["burden_share_base"] == 54
    assert result["burden_share"] == pytest.approx(3400 / 54)
    for keys in GROUPS.values():
        lines = [n for k in keys for n in MEASURES[k].lines]
        assert len(set(lines)) == len(lines)


@pytest.mark.parametrize(
    "bad",
    [
        {"denominator": "rent"},
        {"denominator": "population", "districts": [204]},
        {"metrics": ["population"], "boroughs": ["BRONX", "BRONX"]},
        {"metrics": ["structure"], "districts": [481]},
        {"metrics": ["population"], "citywide": True, "boroughs": ["QUEENS"]},
        {"metrics": ["income"], "categories": ["Noise"]},
        {"denominator": "occupied", "scale": 0},
        {"denominator": "housing_units", "exposure": {"variable": "Fahrenheit"}},
        {"denominator": "occupied", "exposure": {"below": 0, "at_least": 0}},
        {"denominator": "population", "associate": "older_share", "boroughs": ["BRONX", "QUEENS"]},
        {"denominator": "population", "categories": ["roof repair"]},
        {"denominator": "occupied", "start": "2024-12-01"},
        {"metrics": ["sql"]},
        {"denominator": "population", "tract": "36005000100"},
    ],
)
def test_reject_misaligned_or_unknown_profiles(bad: dict) -> None:
    with pytest.raises(ValidationError):
        Profile.model_validate(bad)


def test_count_ranks_city_and_missing_baseline(acs: Path) -> None:
    q = Profile(denominator="population")
    day = date(2025, 1, 1)
    r = analyze(q, "A1", {("BRONX", day): 8, ("QUEENS", day): 10})
    bx = next(row for row in r.rows if row.borough == "BRONX")
    assert bx.metrics == {
        "count": 8,
        "population": 200,
        "population_moe": None,
        "rate": 40,
        "rate_rank": 1,
        "raw_rank": 2,
    }
    assert (
        analyze(Profile(denominator="population", citywide=True), "A2", {("", day): 27})
        .rows[0]
        .metrics["rate"]
        == 270
    )
    with pytest.raises(Unverified):
        analyze(q, "A1", {("", day): 27})
    with pytest.raises(Unverified):
        analyze(q, "A1", None)
    with pytest.raises(InvalidAction):
        profiles.normalize(
            r.model_copy(
                update={
                    "rows": [x.model_copy(update={"metrics": {"population": 0}}) for x in r.rows]
                }
            ),
            {},
        )
    with acs.open("ab") as f:
        f.write(b"corruption")
    with pytest.raises(Unverified):
        analyze(q, "A2", {})


def test_context_medians_no_leakage(acs: Path) -> None:
    q = Profile(metrics=["older_share", "rent", "housing_units"], districts=[204])
    result = analyze(q, "A1", None)
    area, parent = result.rows
    assert area.metrics["housing_units"] == 750 and area.metrics[
        "housing_units_moe"
    ] == pytest.approx(4 * 2**0.5)
    assert (
        "rent" not in area.metrics and parent.borough == "BRONX" and parent.metrics["rent"] == 1502
    )
    payload = (
        Brief(
            question="洋基体育场附近住房怎么样？",
            objectives=["demographics"],
            evidence=[],
            context=Context(places=public_areas("洋基主场", [])),
            profile_results=[result],
        )
        .payload("test")
        .decode()
    )
    assert (
        "36005000100" not in payload and "40.829" not in payload and "edition_sha256" not in payload
    )
    assert "1502" in payload and "CDTA" in payload
    assert (
        study_text("历史租金 [A1.2.rent] ± [A1.2.rent_moe] 美元。", [], [result])[0]
        == "历史租金 1,502 ± 10 美元。"
    )
    for bad in ("[A1.1.rent]", "[A1.2.rent]%", "[A1.3.income]", "租金 99999 美元。"):
        with pytest.raises(InvalidAction):
            study_text(bad, [], [result])


def test_unique_daily_exposure_and_no_pseudoreplication(
    acs: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def panel(q: Study, wid: str, totals: object) -> StudyResult:
        assert q.grain == "day" and totals is None and not q.categories
        series = [
            Series(
                label=b + " · reference",
                members=[],
                method="mean",
                points=[
                    Point(date=d.isoformat(), value=v, contributors=1, derived=0)
                    for d, v in zip(q.days, [0, None, 10, -5], strict=True)
                ],
            )
            for b in q.boroughs
        ]
        return StudyResult(id=wid, query=q, series=series, stations=[])

    monkeypatch.setattr(weather, "analyze", panel)
    q = Profile(
        denominator="occupied",
        categories=["HEAT/HOT WATER"],
        associate="older_share",
        exposure={"below": 10},
        end_inclusive="2025-01-04",
    )
    counts = {
        (b, day): n for b in q.areas for day, n in zip(q.study().days, [5, 100, 20, 0], strict=True)
    }
    r = analyze(q, "A1", counts)
    assert r.rows[-1].metrics["n"] == 5 and r.rows[-1].metrics["pearson"] == 1
    bx = next(row.metrics for row in r.rows if row.borough == "BRONX")
    assert (bx["weather_days"], bx["selected_days"], bx["count"], bx["rate_per_day"]) == (
        3,
        2,
        5,
        125,
    )
    no_days = analyze(Profile(**{**q.model_dump(), "exposure": {"below": -50}}), "A2", counts)
    assert no_days.rows[0].metrics["rate"] is None and no_days.rows[-1].metrics["n"] == 0


def test_special_area_context_not_assignment() -> None:
    o = Objective()
    o.locate(public_areas("纽约大都会主场", []))
    assert o.districts == [] and o.places[0].nearby == [407, 403, 404]
    assert constrain(Query(districts=[407]), o)[0].districts == [407]
    for ids in ([407, 403], [401]):
        with pytest.raises(InvalidAction):
            constrain(Query(districts=ids), o)
    assert "布朗克斯第四社区区" in title("BRONX", 204, True)
    assert "Bronx Community District 4" in title("BRONX", 204, False)
    assert bare_place_followup("那洋基主场呢？") and bare_place_followup("What about Citi Field?")
    assert not bare_place_followup("那洋基主场租金呢？")


@pytest.mark.anyio
async def test_retarget_and_compare_two_real_points(
    acs: Path, synthetic: Callable, monkeypatch: pytest.MonkeyPatch
) -> None:
    seen = []

    def panel(q: Study, wid: str, totals: object, landmark: tuple) -> StudyResult:
        seen.append(landmark)
        return StudyResult(
            id=wid, query=q, stations=[], rows=[Facts(label="area", metrics={"daily_mean": 12})]
        )

    monkeypatch.setattr(weather, "analyze", panel)
    studies = [{"operation": "summary", "variable": v} for v in ["TAVG", "PRCP"]]
    goals = ["weather", "mix", "volume", "demographics"]
    action = {
        "goals": goals,
        "studies": studies,
        "profiles": [{"metrics": ["rent"]}],
        "queries": [{"group_by": ["category"]}],
    }

    def answer(eid: str) -> dict:
        district = "第204报告区" if eid == "E2" else ""
        return {
            "goals": goals,
            "answer": f"{district}首项 [{eid}.1.count] 件，历史月租 [A1.1.rent] 美元。"
            "气温 [W1.1.daily_mean]，降水 [W2.1.daily_mean]。",
        }

    service = agent(
        {**action, "queries": [{"group_by": ["category"], "districts": [407]}]},
        answer("E1"),
        action,
        answer("E2"),
        {"goals": ["comparison", "weather"], "studies": studies},
        {
            "goals": ["comparison", "weather"],
            "answer": "温度 [W1.1.daily_mean] 和 [W2.1.daily_mean]。",
        },
    )
    keys = {"session_id": "demo", "conversation_id": "demo"}
    first = await service.run(
        Ask(message="大都会主场住房和城市问题、气温和降水？"), synthetic, **keys
    )
    second = await service.run(
        Ask(message="那洋基主场呢？", parent=first.parent), synthetic, **keys
    )
    assert first.evidence[0].query.districts == [407]
    assert not second.execution.invalidated and "更正" not in second.answer
    assert "第204" not in second.answer and "第4社区区" in second.answer
    assert second.execution.unanswered == [] and second.evidence[0].query.districts == [204]
    assert service.provider.seen[2].context.retarget and not service.provider.seen[2].evidence
    assert "Yankee Stadium" in second.answer and "Citi Field" not in second.answer
    third = await service.run(
        Ask(message="这两个地方的气候差异明显吗？", parent=second.parent), synthetic, **keys
    )
    assert all(r.status == "success" for r in (first, second, third))
    mets, yankee = (p.anchor for p in public_areas("Citi Field 与洋基主场", []))
    assert seen == [mets, mets, yankee, yankee, mets, yankee, mets, yankee]
    assert len(third.studies) == 4 and not third.profiles and not third.evidence


@pytest.mark.parametrize("separator", ["-", "—", "–", "至", "到"])
def test_range_does_not_collapse_into_the_last_month(separator: str) -> None:
    period = objective(f"2025年1{separator}10月各区供暖投诉").period
    assert (period.start, period.end_inclusive) == ("2025-01-01", "2025-10-31")
    assert objective("2025年10月").period.start == "2025-10-01"


def test_nearby_compare_can_include_other_borough_but_not_distant_external() -> None:
    sites = [
        Station(
            id=f"USW{i:08}",
            name="reference",
            lat=40.8,
            lon=lon,
            borough=area,
            distance_km=1,
            days={"TAVG": 304},
        )
        for i, (area, lon) in enumerate([("QUEENS", -73.9), (None, -73.8), (None, -73.0)])
    ]
    q = Study(operation="compare", boroughs=["BRONX"], include_external=True)
    _, members = weather.select(q, sites, "BRONX", (-73.95, 40.8), False)
    assert [m.id for m in members] == [sites[0].id, sites[1].id]


def test_public_rank_and_station_are_not_raw_data_or_identifiers() -> None:
    assert public_question("比较原始排名和折算排名。")
    assert public_question("比较原始和折算排名。")
    assert public_question("Compare station NOSC8518750 with USI0000KJRB")
    assert not public_question("原始记录") and not public_question("原始排名和每条请求详情")
    assert not public_question("NOSC1234567")


@pytest.mark.anyio
async def test_invalid_district_rate_preserves_separate_estimates(
    acs: Path, synthetic: Callable
) -> None:
    service = agent(
        {
            "goals": ["demographics", "normalization"],
            "profiles": [
                {"metrics": ["rent", "older_share"], "districts": [204], "denominator": "occupied"}
            ],
        },
        {
            "goals": ["demographics"],
            "missing": ["normalization"],
            "answer": "CDTA 占比[A1.1.older_share]，行政区租金 [A1.2.rent]。无匹配分母。",
        },
    )
    r = await service.run(Ask(message="洋基主场的老住房、租金和每千套投诉？"), synthetic)
    assert r.status == "partial" and r.execution.unanswered == ["normalization"]
    assert r.execution.scope_blocks == 1 and not r.execution.operations
    assert r.profiles[0].query.denominator is None and r.profiles[0].query.districts == [204]
    assert "1,502" in r.answer and "CDTA" in r.details


def test_normalized_scope_and_order(acs: Path) -> None:
    assert objective("Heating complaints per 1000 units").numerator == "HEAT/HOT WATER"
    assert objective("只看非住宅供暖投诉").numerator == "Non-Residential Heat"
    assert objective("所有请求和供暖投诉分别是多少？").numerator is None
    assert objective("排除住宅噪音后各区排名").numerator is None
    assert objective("What fuels are used for heating?").numerator is None
    p = analyze(Profile(denominator="occupied", boroughs=["BRONX", "QUEENS"]), "A1", {})
    with pytest.raises(InvalidAction, match="confidence"):
        study_text("ACS 估计有 ±90% 误差。", [], [p])
    assert study_text("按90%置信水平。", [], [p])[0] == "按90%置信水平。"
    with pytest.raises(InvalidAction, match="order"):
        study_text("皇后区、布朗克斯依次为 [A1.1.rate]、[A1.2.rate]。", [], [p])
    assert study_text("Bronx and Queens: [A1.1.rate] and [A1.2.rate] respectively.", [], [p])[1]


@pytest.mark.anyio
async def test_missing_numerator_does_not_turn_specific_rate_into_all_requests(
    acs: Path, synthetic: Callable, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(
        semantic, "collect", lambda *args: [Row(labels=["BRONX", "2025-01-01"], count=5)]
    )
    service = agent(
        {"goals": ["normalization"], "profiles": [{"denominator": "occupied"}]},
        {"goals": ["normalization"], "answer": "每千套 [A1.2.rate] 件。"},
    )
    r = await service.run(
        Ask(message="考虑住房数量后，布朗克斯的供暖投诉是否仍然突出？"), synthetic
    )
    assert r.status == "success" and r.profiles[0].query.categories == ["HEAT/HOT WATER"]
    assert r.execution.scope_repairs == [["categories"]]
    assert r.profiles[0].public()["numerator_311"] == ["HEAT/HOT WATER"]


@pytest.mark.anyio
async def test_model_selects_linked_profile(
    acs: Path, synthetic: Callable, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(
        semantic, "collect", lambda *args: [Row(labels=["BRONX", "2025-01-01"], count=5)]
    )
    service = agent(
        {"goals": ["normalization"], "profiles": [{"denominator": "population"}]},
        {"goals": ["normalization"], "answer": "每千人 [A1.2.rate] 件。另有 [A1.9.rate] 件。"},
    )
    response = await service.run(Ask(message="比较五区每千人请求数。"), synthetic)
    assert response.status == "partial" and response.answer == "每千人 25 件。"
    assert len(response.execution.operations) == 1 and response.execution.published_ids == ["A1"]
    assert response.execution.timeline[0]["inputs"] == ["acs5_2024", "nyc311"]
    assert Decision.from_wire(
        {"goals": ["demographics"], "profiles": [{"metrics": ["age"]}]}
    ).profiles
