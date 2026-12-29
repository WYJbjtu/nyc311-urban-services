"""Small synthetic studies, no network or live edition required."""

import hashlib
import json
import sqlite3
from collections.abc import Callable
from contextlib import closing
from datetime import date
from pathlib import Path

import pytest
from pydantic import ValidationError

from backend.app.ai import semantic, weather
from backend.app.ai.datasets import VARIABLES, Member, Point, Series, Station, Study
from backend.app.ai.decisions import Ask, Brief, Context
from backend.app.ai.geography import public_areas
from backend.app.ai.grounding import bind
from backend.app.ai.meaning import Objective
from backend.app.ai.semantic import InvalidAction, Query, Row, Table, Unverified
from backend.app.ai.study_review import data_note, study_text
from backend.app.ai.weather_stats import corr, index, paired, weekly
from backend.app.ai.weather_store import SCHEMA, UNITS
from tests.test_analyst import agent

A, B, C = "USW00000001", "USW00000002", "USW00000003"
END = "2025-01-05"


@pytest.fixture
def stations(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    path = tmp_path / "accepted.sqlite"
    monkeypatch.setattr(weather, "STORE", path)
    with closing(sqlite3.connect(path)) as db:
        db.executescript(SCHEMA)
        for i, sid in enumerate([A, B, C]):
            db.execute(
                "INSERT INTO stations VALUES(?,?,?,?,?,?,?,?)",
                (
                    sid,
                    f"Site {i}",
                    40.81 + i * 0.02,
                    -73.92,
                    None if i == 2 else "BRONX",
                    1 if i == 2 else 0,
                    9,
                    "test",
                ),
            )
            for j in range(1, 6):
                if i + j in {1, 5} and i != 2:
                    continue
                var = "TAVG" if i < 2 else "PRCP"
                db.execute(
                    "INSERT INTO observations VALUES(?,?,?,?,?,?,?,?)",
                    (
                        sid,
                        f"2025-01-0{j}",
                        var,
                        float(i + j),
                        "observed" if i else "derived",
                        "",
                        sid,
                        UNITS[var],
                    ),
                )
        db.commit()
    path.with_suffix(".json").write_text(
        json.dumps(dict(sqlite_sha256=hashlib.sha256(path.read_bytes()).hexdigest(), units=UNITS))
    )
    return path


def test_population_variable_selection_gaps_traceable(stations: Path) -> None:
    report = weather.analyze(Study(operation="coverage", end_inclusive=END), "W1", None)
    assert len(report.stations) == 3 and not report.series
    assert report.stations[-1].borough is None
    assert report.stations[-1].days["PRCP"] == 5 and report.stations[-1].days["TAVG"] == 0
    assert report.stations[0].derived == 3 and report.rows[-1].metrics["PRCP_complete"] == 1
    q = Study(operation="summary", end_inclusive=END, min_coverage=0.5)
    result = weather.analyze(q, "W2", None)
    assert {s.id for s in result.stations} == {A, B}
    (series,) = result.series
    assert [p.value for p in series.points] == [None, 2.5, 3.5, None, None]
    assert series.method == "mean" and series.points[1].derived == 1
    assert result.rows[0].metrics["gaps"] == 3
    q = Study(operation="summary", end_inclusive=END, variable="PRCP")
    assert not weather.analyze(q, "W", None).series
    external = weather.analyze(q.model_copy(update={"include_external": True}), "W", None)
    assert external.series[0].method == "proxy" and external.stations[0].id == C
    with pytest.raises(InvalidAction):
        weather.analyze(q.model_copy(update={"stations": ["USW00000099"]}), "W", None)
    with stations.open("ab") as f:
        f.write(b"changed")
    with pytest.raises(Unverified):
        weather.analyze(q, "W", None)


def test_mixed_units_rejected_even_inside_store(stations: Path) -> None:
    with closing(sqlite3.connect(stations)) as db:
        db.execute("UPDATE observations SET unit='inches' WHERE variable='PRCP'")
        db.commit()
    with pytest.raises(Unverified):
        weather.load(Study(operation="coverage"))


def test_no_cross_product_valid_zeros_and_sensitivity(stations: Path) -> None:
    q = Study(operation="sensitivity", end_inclusive=END, min_coverage=0.5, lags=[0, 1], bins=[3])
    counts = {("", date(2025, 1, 3)): 9, ("", date(2025, 1, 4)): 7}
    result = weather.analyze(q, "W1", counts)
    assert len(result.series) == 2
    assert {s.members[0].id: s.fit_excluded_dates for s in result.series} == {
        A: ["2025-01-04"],
        B: ["2025-01-01", "2025-01-05"],
    }
    for s in result.series:
        assert [p.count for p in s.points] == [0, 0, 9, 7, 0]
        assert len(index(s)) == 5
    fits = [r for r in result.rows if "pearson" in r.metrics]
    assert len(fits) == 4
    assert all(r.metrics["n"] == 2 and r.metrics["pearson"] is None for r in fits)
    for i in range(2):
        buckets = [
            r for r in result.rows if r.series == i and r.lag == 0 and "mean_requests" in r.metrics
        ]
        assert sum(r.metrics["n"] for r in buckets) == 2
    message = json.loads(
        Brief(
            question="Compare rainfall",
            context=Context(),
            evidence=[],
            objectives=["weather"],
            study_results=[result],
        ).payload("deepseek-flash")
    )["messages"][1]["content"]
    assert '"lon"' not in message and '"points"' not in message and '"lat"' not in message
    assert "pearson" in message and '"count"' not in message
    assert study_text("共[W1.1.common_n]天。", [result])[0] == "共2天。"
    for text in [
        "r=[W1.3.pearson]",
        "n=[W1.99.n]",
        "r=0.712345",
        "样本有999天。",
        "USW00098765",
        "这些证明了因果关系。",
    ]:
        with pytest.raises(InvalidAction):
            study_text(text, [result])


def test_sensitivity_holds_population_fixed_within_borough(stations: Path) -> None:
    q = Study(
        operation="sensitivity",
        boroughs=["MANHATTAN", "BRONX"],
        by_borough=True,
        end_inclusive=END,
        min_coverage=0.5,
    )
    result = weather.analyze(
        q, "W1", {("MANHATTAN", date(2025, 1, 2)): 11, ("BRONX", date(2025, 1, 2)): 9}
    )
    assert len(result.series) == 4
    for s in result.series:
        assert s.method == "proxy"
        assert [p.count for p in s.points] == [
            0,
            11 if s.label.startswith("MANHATTAN") else 9,
            0,
            0,
            0,
        ]
    sparse = weather.analyze(q.model_copy(update={"min_coverage": 0.8}), "W2", {})
    assert "only one eligible station" in data_note(sparse, False)
    assert "仅一个合格站" in data_note(sparse, True)
    sql_only = weather.analyze(
        Study(operation="summary", end_inclusive=END, method="nearest"), "W3", None, (-73.92, 40.83)
    )
    assert B in data_note(sql_only, False) and "代理站" in data_note(sql_only, True)


def test_lag_uses_calendar_not_next_valid_row_and_average_ranks() -> None:
    days = [
        Point(date=f"2025-01-0{i}", value=v, count=10 * i, contributors=1, derived=0)
        for i, v in [(1, 3), (2, None), (3, 2), (5, 7)]
    ]
    series = Series(label="a", method="station", members=[Member(id=A)], points=days)
    assert paired(series, 1, "day", None) == [(date(2025, 1, 1), 3, 20)]
    assert paired(series, -1, "day", None) == [(date(2025, 1, 3), 2, 20)]
    assert corr([1, 2, 3], [1, 1, 3], rank=True) == 0.86603
    assert corr([2, 2, 2], [3, 4, 1]) is None
    assert corr([1, 3, 9], [10, 8, 2]) == -1
    series.points.append(days[0])
    with pytest.raises(Unverified):
        index(series)


def test_zero_fill_only_when_verified_complete(monkeypatch: pytest.MonkeyPatch) -> None:
    def missing(c: object, q: Query, t: Table) -> list:
        t.coverage = "partial"
        return []

    monkeypatch.setattr(semantic, "collect", missing)
    with pytest.raises(InvalidAction):
        weather.counts(None, Study(operation="association"))
    row = Row(labels=["2025-01-02"], count=8)
    monkeypatch.setattr(semantic, "collect", lambda *args: [row, row])
    with pytest.raises(Unverified):
        weather.counts(None, Study(operation="association"))


def test_weekly_incomplete_endpoints_and_weather_gaps() -> None:
    days = [
        Point(date=f"2025-01-{i:02}", value=1, count=2, contributors=1, derived=0, ids=[A])
        for i in range(1, 16)
    ]
    buckets = weekly(days, "PRCP")
    assert [(p.value, p.count) for p in buckets] == [(None, None), (7, 14), (None, None)]
    assert weekly(days, "TMIN")[1].value == 1
    days[6].value = None
    assert weekly(days, "TMIN")[1].value is None and weekly(days, "TMIN")[1].count == 14


def test_proxies_and_explicit_weighting_no_sparse_interpolation() -> None:
    q = Study(operation="summary", method="idw", end_inclusive="2025-01-01")
    members = [Member(id=s, distance_km=d) for s, d in zip([A, B, C], [1, 2, 2], strict=True)]
    obs = {(s, date(2025, 1, 1)): (v, False) for s, v in zip([A, B, C], [8, 2, 2], strict=True)}
    assert weather.build(q, "a", "idw", members, obs, None).points[0].value == 6
    assert weather.build(q, "a", "idw", members[:2], obs, None).points[0].value is None
    sites = [
        Station(
            id=s,
            name=s,
            lat=40.7,
            lon=-74 + i * 0.02,
            borough=None,
            distance_km=1,
            days=dict.fromkeys(VARIABLES, i),
        )
        for i, s in enumerate((A, B, C))
    ]
    method, group = weather.select(
        q.model_copy(update={"method": "nearest"}), sites, "BRONX", (-74, 40.7), True
    )
    assert method == "proxy" and group[0].id == B and 1 < group[0].distance_km < 2
    assert weather.select(q, sites, "NYC", (-74, 40.7), True)[1] == []


@pytest.mark.parametrize(
    "args",
    [
        dict(end_inclusive="2025-12-01"),
        dict(categories=["unspecified category"]),
        dict(districts=[164]),
        dict(stations=[A, A]),
        dict(lags=[304]),
        dict(variable="Fahrenheit"),
        dict(operation="compare", method="idw"),
        dict(bins=[1, 1]),
        dict(min_coverage=2),
        dict(sql="abc"),
    ],
)
def test_study_schema(args: dict) -> None:
    with pytest.raises(ValidationError):
        Study.model_validate({"operation": "association", **args})


@pytest.mark.anyio
async def test_studies_in_product_loop_and_followup(
    stations: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def snapshot(work: Callable) -> None:
        work(None)

    monkeypatch.setattr(semantic, "verify", lambda c: None)
    monkeypatch.setattr(semantic, "collect", lambda c, q, t: [Row(labels=["2025-01-02"], count=10)])
    service = agent(
        {
            "goals": ["association"],
            "studies": [
                dict(
                    operation="association",
                    variable="TAVG",
                    end_inclusive=END,
                    categories=["Rodent"],
                )
            ],
        },
        {"goals": ["association"], "answer": "共[W1.2.n]天，相关系数[W1.2.pearson]。"},
        {"goals": ["discussion"], "answer": "共变不等于因果。"},
    )
    ids = dict(session_id="a", conversation_id="b")
    reply = await service.run(Ask(message="气温与鼠患有什么关联？"), snapshot, **ids)
    assert reply.status == "success" and reply.study_references == ["W1.2.n", "W1.2.pearson"]
    assert len(reply.studies) == 1 and len(reply.execution.operations) == 1
    follow = await service.run(
        Ask(message="为什么不能证明因果？", parent=reply.parent), snapshot, **ids
    )
    assert follow.status == "success" and not follow.execution.tool_calls
    assert service.provider.seen[-1].context.previous_studies[0].categories == ["Rodent"]


@pytest.mark.anyio
async def test_public_landmark_and_mixed_area_followup(monkeypatch: pytest.MonkeyPatch) -> None:
    async def snapshot(work: Callable) -> None:
        work(None)

    def sample(c: object, q: Query, eid: str) -> Table:
        return Table(
            id=eid, query=q, total=10, rows=[Row(labels=["Noise"], count=10, share=20, base=50)]
        )

    monkeypatch.setattr(semantic, "verify", lambda c: None)
    monkeypatch.setattr(semantic, "aggregate", sample)
    options = dict(group_by=["category"], categories=["Noise"], all_categories_base=True)
    service = agent(
        dict(goals=["mix"], queries=[{"group_by": ["category"]}]),
        dict(goals=["mix"], answer="该区共有[E1.1.count]条噪音请求。"),
        dict(
            goals=["comparison"],
            queries=[dict(**options, districts=[204]), dict(**options, boroughs=["BROOKLYN"])],
        ),
        dict(goals=["comparison"], answer="该区为[E2.1.share]，布鲁克林为[E3.1.share]。"),
    )
    ids = dict(session_id="x", conversation_id="y")
    initial = await service.run(
        Ask(message="我想在洋基体育场附近居住，这里有什么城市问题吗？"), snapshot, **ids
    )
    assert "204" not in initial.answer and "204" in initial.details
    assert initial.evidence[0].query.districts == [204]
    brief = service.provider.seen[0].payload("deepseek-flash").decode()
    assert "Yankee Stadium" in brief and "40.829" not in brief and "anchor" not in brief
    follow = await service.run(
        Ask(message="这里的噪音问题和布鲁克林相比怎么样？", parent=initial.parent), snapshot, **ids
    )
    assert [(t.query.districts, t.query.boroughs) for t in follow.evidence] == [
        ([204], ["BRONX"]),
        ([], ["BROOKLYN"]),
    ]
    assert "10/50" in follow.details and "10/50" not in follow.answer


@pytest.mark.anyio
async def test_inventory_is_not_reinterpreted_by_provider(stations: Path) -> None:
    async def forbidden(work: Callable) -> None:
        raise AssertionError("weather alone should never open a 311 snapshot")

    service = agent(
        dict(goals=["coverage"], studies=[dict(operation="coverage", end_inclusive=END)]),
        dict(goals=["coverage"], answer="All 73 stations are complete."),
    )
    reply = await service.run(Ask(message="Station coverage by borough?"), forbidden)
    assert reply.execution.explanation_source == "renderer"
    assert "73 stations" not in reply.answer and "2 selected NYC sites" in reply.answer
    assert "Site 0: TAVG 3" in reply.answer and "Site 1: TAVG 4" in reply.answer


@pytest.mark.anyio
async def test_explicit_citywide_scope_and_study_extras(
    stations: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def snapshot(work: Callable) -> None:
        work(None)

    monkeypatch.setattr(semantic, "verify", lambda c: None)
    monkeypatch.setattr(semantic, "collect", lambda c, q, t: [Row(labels=["2025-01-02"], count=10)])
    service = agent(
        dict(
            goals=["association"],
            studies=[
                dict(
                    operation="association",
                    city_only=True,
                    by_borough=True,
                    chart="scatter",
                    end_inclusive=END,
                    categories=["Rodent"],
                )
            ],
        ),
        dict(goals=["association"], answer="共[W1.2.n]天，Pearson [W1.2.pearson]。"),
    )
    reply = await service.run(Ask(message="全市气温与鼠患的同期相关性，画图。"), snapshot)
    assert not reply.studies[0].query.by_borough
    assert reply.studies[0].series[0].label.startswith("NYC")


def test_selected_total_and_all_category_denominator_are_different() -> None:
    t = Table(
        id="E1",
        query=Query(
            group_by=["category"], categories=["Noise", "Noise - Park"], all_categories_base=True
        ),
        total=12,
        rows=[
            Row(labels=["Noise"], count=7, base=50),
            Row(labels=["Noise - Park"], count=5, base=50),
        ],
    )
    assert t.selected_share == 24 and t.public()["selection"]["all_categories"] == 50
    assert (
        bind("合计[E1.total]/[E1.1.base]，占比[E1.selected_share]。", [t]).text
        == "合计12/50，占比24%。"
    )
    assert not bind("该区全部请求[E1.total]条。", [t]).text


def test_district_scope_not_a_numeric_claim() -> None:
    o = Objective()
    o.locate(public_areas("洋基体育场", []))
    t = Table(id="E1", query=Query(boroughs=o.boroughs, districts=o.districts), total=300)
    assert not bind("第4社区区（204）有[E1.total]件。", [t]).rejected
    assert bind("错误的数字204件。", [t]).rejected
