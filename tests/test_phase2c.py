"""Small synthetic cohorts. Nothing here requires a network, credential or installed data."""

import csv
import gzip
import io
import json
import sqlite3
from collections.abc import Callable
from contextlib import closing
from pathlib import Path

import httpx
import pytest
from pydantic import ValidationError

from backend.app.ai import housing, housing_store, place_tools, profiles
from backend.app.ai.decisions import Ask, Brief, Context, Decision
from backend.app.ai.geography import PublicArea
from backend.app.ai.housing import Housing, analyze
from backend.app.ai.privacy import public_question
from backend.app.ai.semantic import InvalidAction, Unverified
from backend.app.ai.study_review import check_housing_order, study_text
from scripts import hpd, hpd_build
from tests.test_analyst import agent, fixture
from tests.test_analyst import synthetic as synthetic
from tests.test_phase2b import acs as acs


@pytest.fixture
def store(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    root = tmp_path / "hpd"
    path = root / "accepted.sqlite"
    folder = root / "20261222T000000Z"
    folder.mkdir(parents=True)
    monkeypatch.setattr(housing_store, "STORE", path)
    with closing(sqlite3.connect(path)) as db:
        db.executescript(hpd_build.SCHEMA)
        db.executemany(
            "INSERT INTO codes VALUES(?,?,?,?)",
            [
                ("550", "mold", "CLEANING", "550 - Mold"),
                ("666", "heat", "HEAT AND HOT WATER", "666 - Heat"),
                ("672", "access", "HEAT AND HOT WATER", "672 - Access"),
                ("664", "heat", "HEAT AND HOT WATER", "664 - Heat"),
                ("966", "heat", "HEAT AND HOT WATER", "966 - Heat"),
                ("964", "heat", "HEAT AND HOT WATER", "964 - Heat"),
            ],
        )
        db.executemany(
            "INSERT INTO buildings(buildingid,boroid,district,covered,page) VALUES(?,?,?,?,0)",
            [(11, 2, 201, 1), (12, 2, 201, 1), (13, 2, 201, 0), (14, 1, 105, 1)],
        )
        db.executemany(
            """INSERT INTO violations(violationid,buildingid,boroid,district,covered,class,
              ordernumber,novissueddate,novtype,violationstatus,currentstatusdate,page)
            VALUES(?,?,?,?,?,?,?,?,?,?,'2026-01-22',0)""",
            [
                (101, 11, 2, 201, 1, "C", "666", "2025-01-01", "Reissued", "Close"),
                (102, 11, 2, 201, 1, "C", "666", "2025-10-31", "Original", "Open"),
                (103, 13, 2, 201, 0, "A", "672", "2025-03-29", "Original", "Close"),
                (104, 15, 2, None, 0, "B", "550", "2025-03-29", "Original", "Open"),
                (105, 14, 1, 105, 1, "I", None, "2025-05-01", "Original", None),
            ],
        )
        db.commit()
    observed = "2026-12-22T00:00:00+00:00"
    manifest = folder / "manifest.json"
    hpd.save(manifest, {s: {"pages": [{"observed_at": observed}]} for s in hpd.FIELDS})
    hpd.save(
        path.with_suffix(".json"),
        dict(
            schema=1,
            edition=folder.name,
            observed_at=observed,
            inventory_observed_at=observed,
            manifest_sha256=hpd.sha(manifest),
            sqlite_sha256=hpd.sha(path),
        ),
    )
    return path


def test_identity_inclusive_issuance_and_different_bases(store: Path, acs: Path) -> None:
    q = Housing(boroughs=["BRONX"])
    m = analyze(q, "H1").rows[0].metrics
    assert (m["violations"], m["buildings"], m["covered"]) == (4, 3, 2)
    assert (m["matched_violations"], m["matched_buildings"]) == (2, 1)
    assert (m["per_100_buildings"], m["affected_pct"], m["per_1000_units"]) == (100, 50, 40)
    r = analyze(Housing(districts=[201]), "H1").rows[0]
    assert r.metrics["violations"] == 3 and r.metrics.get("per_1000_units") is None
    for day in ["2025-01-01", "2025-10-31"]:
        result = analyze(Housing(start=day, end_inclusive=day, status="Open"), "H1")
        assert result.rows[0].metrics["violations"] == int(day == "2025-10-31")
    assert analyze(Housing(notice="Reissued"), "H1").rows[0].metrics["violations"] == 1
    assert analyze(Housing(conditions=["heat"]), "H1").rows[0].metrics["violations"] == 2
    full = analyze(Housing(categories=["HEAT AND HOT WATER"]), "H1")
    assert full.rows[0].metrics["violations"] == 3
    assert analyze(Housing(orders=["550"]), "H1").rows[0].metrics["buildings"] == 1
    assert analyze(Housing(classes=["I"]), "H1").rows[0].metrics["violations"] == 1
    status = analyze(Housing(group_by=["status"]), "H1")
    assert {r.group: r.metrics["violations"] for r in status.rows} == {
        "Open": 2,
        "Close": 2,
        "Unmapped": 1,
    }
    by_category = analyze(Housing(group_by=["category"], top=1), "H1")
    assert by_category.rows[0].metrics["share_pct"] == 60
    by_month = analyze(Housing(group_by=["month"]), "H1")
    assert [r.metrics["violations"] for r in by_month.rows] == [1, 0, 2, 0, 1, 0, 0, 0, 0, 1]
    assert housing.rate(1, 0, 100) is None


def test_missing_integrity_and_nonzero_placeholders(
    store: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(profiles, "STORE", store.parent / "missing.sqlite")
    missing = analyze(Housing(), "H1")
    assert missing.rows[0].metrics["violations"] == 5
    assert "per_1000_units" not in missing.rows[0].metrics
    assert any("ACS unavailable" in note for note in missing.notes)
    empty = analyze(Housing(districts=[103], group_by=["class"]), "H1")
    assert all(
        r.metrics["violations"] == 0
        and r.metrics["share_pct"] is None
        and r.metrics["affected_pct"] is None
        for r in empty.rows
    )
    with pytest.raises(InvalidAction):
        analyze(Housing(categories=["NO SUCH LABEL"]), "H1")
    with pytest.raises(InvalidAction):
        analyze(Housing(orders=["9999"]), "H1")
    with store.open("ab") as f:
        f.write(b"x")
    with pytest.raises(Unverified):
        analyze(Housing(), "H1")
    store.unlink()
    with pytest.raises(InvalidAction):
        analyze(Housing(), "H1")


@pytest.mark.parametrize(
    "args",
    [
        {"start": "2024-12-31"},
        {"end_inclusive": "2025-11-01"},
        {"classes": ["D"]},
        {"buildingid": 1},
        {"group_by": ["bin"]},
        {"group_by": ["month", "district"]},
        {"districts": [481]},
        {"districts": [109], "boroughs": ["BRONX"]},
        {"districts": [109], "group_by": ["borough"]},
        {"conditions": ["black mold"]},
        {"categories": ["CLEANING"], "orders": ["550"]},
        {"orders": ["1);"]},
        {"compare_311": ["HEAT/HOT WATER"], "group_by": ["class"]},
        {"compare_311": ["Heat"]},
        {"associate": "older_share", "group_by": ["district"]},
    ],
)
def test_closed_projection(args: dict) -> None:
    with pytest.raises(ValidationError):
        Housing.model_validate(args)


def test_aggregate_boundary_and_links(store: Path, acs: Path) -> None:
    q = Housing(compare_311=["HEAT/HOT WATER"], conditions=["heat"], group_by=["borough"])
    with pytest.raises(Unverified):
        analyze(q, "H1")
    with pytest.raises(Unverified):
        analyze(q, "H1", {("BRONX", "2025-01"): 123})
    h = analyze(q, "H1", {("BRONX", None): 8})
    assert h.rows[1].metrics["requests_per_1000_units"] == 80
    assert h.rows[1].metrics["per_1000_units"] == 20
    assert h.rows[2].metrics["requests"] == 0
    assert h.public()["count_vs_per_1000_units"]["unchanged"]
    b = Brief(
        question="What about heating?",
        context=Context(),
        objectives=["housing"],
        evidence=[],
        housing_results=[h],
    )
    payload = json.loads(b.payload("script"))
    data = payload["messages"][1]["content"]
    for key in ["violationid", "buildingid", "bin", "bbl", "currentstatusdate", "edition_sha256"]:
        assert f'"{key}"' not in data.lower()
    assert "housing_results" in data and "requests_per_1000_units" in data
    assert not public_question("HPD BuildingID: 11") and public_question("HPD 违规是什么？")
    text, refs = study_text("[H1.2.affected_pct] of covered buildings.", [], housing=[h])
    assert text == "50% of covered buildings." and refs == ["H1.2.affected_pct"]
    for value in ["[H1.2.violations]%", "[H1.2.address]", "[H1.9.violations]"]:
        with pytest.raises(InvalidAction):
            study_text(value, [], housing=[h])
    decision = Decision.from_wire(
        {"goals": ["housing"], "housing": [{}], "search_places": [{"name": "Example Hall"}]}
    )
    assert decision.search_places and not decision.housing


@pytest.mark.anyio
async def test_housing_workflow_reuses_rows_and_corrects_false_rank(
    store: Path, acs: Path, synthetic: Callable
) -> None:
    query = {"goals": ["housing"], "housing": [{"group_by": ["borough"], "classes": ["C"]}]}
    service = agent(
        query,
        {"goals": ["housing"], "sources": ["H1"], "answer": "按套数折算，布朗克斯排名下降。"},
        {
            "goals": ["housing"],
            "sources": ["H1"],
            "answer": "布朗克斯有 [H1.2.violations] 条，排名并没有下降。",
            "visuals": ["H1"],
        },
    )
    r = await service.run(Ask(message="五区 C 类住房违规按套数折算后，排名会变吗？"), synthetic)
    assert r.status == "success" and "2 条" in r.answer and r.visuals == ["H1"]
    assert len(r.housing) == 1
    assert any("unchanged" in f for f in service.provider.seen[-1].feedback)
    repeat = agent(
        query, query, {"goals": ["housing"], "sources": ["H1"], "answer": "已查到分类。"}
    )
    repeated = await repeat.run(Ask(message="C 类住房违规"), synthetic)
    assert repeated.execution.repeated_tools == 1 and len(repeated.housing) == 1


@pytest.mark.anyio
async def test_aligned_borough_comparison_preserves_311_filter_and_figure(
    store: Path, acs: Path, synthetic: Callable
) -> None:
    both = {"group_by": ["borough"], "boroughs": ["BRONX", "QUEENS"]}
    q = {**both, "agencies": ["HPD"], "categories": ["HEAT/HOT WATER"]}
    h = {**both, "classes": ["C"]}
    service = agent(
        {"goals": ["housing"], "queries": [q], "housing": [h]},
        {
            "goals": ["housing"],
            "sources": ["H1", "E1"],
            "answer": "布朗克斯有 [H1.1.requests] 条请求。",
            "visuals": [],
        },
    )
    r = await service.run(Ask(message="请用一张图并排比较各区 311 和 HPD。"), synthetic)
    assert r.status == "success" and r.visuals == ["H1"]
    result = r.housing[0]
    assert result.query.request_agencies == ["HPD"] and result.query.compare_311 == q["categories"]
    assert r.execution.timeline[0]["inputs"] == ["hpd", "acs5_2024", "nyc311", "E1"]
    assert result.rows[0].metrics["requests_per_1000_units"] == 20
    ranks = result.ranks()
    assert dict(ranks["311_ranks"]["requests_per_1000_units"]) == {"QUEENS": 1, "BRONX": 2}
    check_housing_order("布朗克斯违规率高于皇后区。", ranks, "每千套")
    for wrong in ["布朗克斯违规率低于皇后区。", "皇后区两项都排第一。"]:
        with pytest.raises(InvalidAction, match="HPD ranking"):
            check_housing_order(wrong, ranks, "每千套")
    raw = analyze(Housing.model_validate(h), "H1")
    same = fixture(housing.Query.model_validate(q))
    assert not housing.align_batch(raw, same.model_copy(update={"truncated": True}))
    assert not housing.align_batch(raw, same.model_copy(update={"rows": same.rows[:1]}))
    assert not housing.align_batch(raw, fixture(housing.Query(**q, start="2025-02-01")))
    assert not raw.query.compare_311


@pytest.mark.anyio
async def test_site_clarification_preserves_housing_scope(
    store: Path, acs: Path, synthetic: Callable, monkeypatch: pytest.MonkeyPatch
) -> None:
    def search(term: place_tools.PlaceSearch) -> list[PublicArea]:
        b, code = ("BRONX", 201) if term.name.startswith("North") else ("MANHATTAN", 105)
        return [
            PublicArea(name=term.name, borough=b, district=code, note="test", anchor=(-73.9, 40.7))
        ]

    monkeypatch.setattr(place_tools, "search", search)
    measure = {"goals": ["housing"], "use_places": ["P1"], "housing": [{"conditions": ["heat"]}]}
    answer = {
        "goals": ["housing"],
        "answer": "Found [H1.1.violations] heating violations.",
        "sources": ["H1"],
        "topics": ["relocation"],
    }
    service = agent(
        {"goals": ["housing"], "search_places": [{"name": "North Hall"}]},
        measure,
        answer,
        {"goals": ["discussion"], "answer": "Which site?", "clarify": {"slot": "area"}},
        {
            "goals": ["housing"],
            "search_places": [{"name": "South Hall"}],
            "topics": ["maintenance"],
        },
        {"goals": ["discussion"], "answer": "Check the new area first."},
        measure,
        answer,
    )
    context = {"session_id": "trial", "conversation_id": "trial"}
    a = await service.run(Ask(message="Heating violations near North Hall?"), synthetic, **context)
    b = await service.run(
        Ask(message="换到另一所大学，其他比较条件不变。", parent=a.parent), synthetic, **context
    )
    c = await service.run(Ask(message="South Hall", parent=b.parent), synthetic, **context)
    assert a.housing[0].rows[0].metrics["violations"] == 2 and b.status == "clarify"
    assert c.housing[0].query.districts == [105] and c.housing[0].rows[0].metrics["violations"] == 0
    assert service.provider.seen[4].context.retarget
    assert service.provider.seen[4].context.previous_housing[0].conditions == ["heat"]
    assert "heat" in service.provider.seen[5].context.discussion_topics
    assert any("previous_housing" in msg for msg in service.provider.seen[6].feedback)


@pytest.mark.anyio
async def test_rejects_historical_open_and_conversion_claims(
    store: Path, acs: Path, synthetic: Callable
) -> None:
    for error in [
        "截至2025年十月仍未结 [H1.1.violations] 条。",
        "投诉查实率为 [H1.1.affected_pct]。",
    ]:
        service = agent(
            {"goals": ["housing"], "housing": [{"status": "Open"}]},
            {"goals": ["housing"], "answer": error, "sources": ["H1"]},
            {
                "goals": ["housing"],
                "answer": "采集时未结 [H1.1.violations] 条，不能还原期末未结量。",
                "sources": ["H1"],
            },
        )
        r = await service.run(Ask(message="HPD未结数？"), synthetic)
        assert r.status == "success" and r.answer.startswith("采集时未结 2 条")
        assert r.execution.removed_claims and service.provider.seen[-1].feedback


def page(source: str, k: int) -> bytes:
    fp = io.StringIO()
    writer = csv.writer(fp)
    writer.writerow(hpd.FIELDS[source])
    values = {
        "buildingid": str(k),
        "violationid": str(k),
        "novissueddate": "2025-10-31T00:00:00.000",
    }
    writer.writerow([values.get(x, "") for x in hpd.FIELDS[source]])
    return fp.getvalue().encode()


def test_acquisition_recovery_keysets_and_tampering(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    requested = []
    interrupted = True

    def inspect(client: httpx.Client, folder: Path, source: str) -> dict:
        doc = folder / hpd.DICTIONARY[source]
        doc.write_bytes(b"dictionary")
        return dict(
            source=source,
            where=hpd.WHERE if source == hpd.V else "",
            fields=hpd.FIELDS[source],
            dictionary_sha256=hpd.sha(doc),
        )

    def get(client: httpx.Client, target: str, **params: str) -> httpx.Response:
        src = Path(target).stem
        key = hpd.FIELDS[src][0]
        if src == hpd.V:
            assert params["$where"].startswith(hpd.WHERE)
        headers = {"last-modified": "unchanged"}
        if target.endswith(".json"):
            return httpx.Response(
                200,
                headers=headers,
                json=[
                    {
                        "count": "2",
                        "count_distinct_" + key: "2",
                        "min_" + key: "1",
                        "max_" + key: "2",
                    }
                ],
            )
        number = 2 if f"{key} > 1" in params.get("$where", "") else 1
        assert params["$order"] == key + " ASC" and "$offset" not in params
        assert not {"novdescription", "apartment", "story", "housenumber", "streetname"} & set(
            params["$select"].split(",")
        )
        requested.append((src, number))
        if interrupted and (src, number) == (hpd.V, 2):
            raise RuntimeError("connection lost")
        return httpx.Response(200, headers=headers, content=page(src, number))

    monkeypatch.setattr(hpd, "get", get)
    monkeypatch.setattr(hpd, "inspect", inspect)
    monkeypatch.setattr(hpd, "PAGE", 1)
    with pytest.raises(RuntimeError, match="connection lost"):
        hpd.acquire(tmp_path)
    interrupted = False
    hpd.acquire(tmp_path)
    hpd.acquire(tmp_path)
    assert requested == [(hpd.B, 1), (hpd.B, 2), (hpd.V, 1), (hpd.V, 2), (hpd.V, 2)]
    raw = tmp_path / f"{hpd.V}-0001.csv.gz"
    assert gzip.decompress(raw.read_bytes()) == page(hpd.V, 2)
    raw.write_bytes(b"changed")
    with pytest.raises(ValueError, match="Changed artifact"):
        hpd.acquire(tmp_path)
    with pytest.raises(ValueError, match="duplicate"):
        hpd.scan(hpd.V, page(hpd.V, 2), 2)
    with pytest.raises(ValueError, match="cohort"):
        hpd.scan(hpd.V, page(hpd.V, 1).replace(b"2025-10-31", b"2025-11-01"), None)
    assert hpd_build.district(1, "81") is None and hpd_build.district(2, "6") == 206
    assert hpd_build.calendar("2025-10-31T00:00:00.000") == "2025-10-31"
