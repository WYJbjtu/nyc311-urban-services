"""Opt-in, read-only Phase 2D cross-source regression and optional local UI fixtures."""

import json
import os
from collections.abc import Callable
from pathlib import Path

import pytest
from sqlalchemy import Connection

from backend.app.ai.decisions import Ask, Reply
from backend.app.ai.semantic import Query, aggregate, verify
from backend.app.db.reader import Reader, create_pool
from evaluation.ai.product_oracle import verify as independent
from tests.market_reference import amount, check_borough_comparison, check_share, series
from tests.test_ai import forbidden
from tests.test_analyst import agent

pytestmark = [
    pytest.mark.integration,
    pytest.mark.anyio,
    pytest.mark.skipif(os.getenv("NYC311_AI_READ_TEST") != "1", reason="needs project editions"),
]
ROOT = Path(__file__).resolve().parents[1] / ".local/ai/phase2d/fixtures"


def fixture(name: str, message: str, reply: Reply) -> None:
    assert not reply.execution.attempts
    if os.getenv("PHASE2D_BROWSER_FIXTURES") != "1":
        return
    ROOT.mkdir(parents=True, exist_ok=True, mode=0o700)
    data = {
        "kind": "scripted offline plan; real read-only observations",
        "message": message,
        "reply": reply.model_dump(mode="json"),
    }
    with (ROOT / f"{name}.json").open("w", encoding="utf-8") as stream:
        os.fchmod(stream.fileno(), 0o600)
        json.dump(data, stream, ensure_ascii=False, allow_nan=False)


async def test_district_noise_maintenance_rent() -> None:
    pool = create_pool()
    try:

        async def snapshot(work: Callable[[Connection], None]) -> None:
            with Reader(pool).snapshot() as c:
                assert c.exec_driver_sql("SHOW transaction_read_only").scalar_one() == "on"
                work(c)

        service = agent(
            {
                "goals": ["rentals", "housing", "comparison"],
                "rentals": [{"bedrooms": [0]}],
                "housing": [{"group_by": ["district"]}],
            },
            {
                "goals": ["rentals", "housing", "comparison"],
                "sources": ["R1", "H1"],
                "visuals": [],
                "answer": "看房时分时段试听，留意卧室临街情况和楼内最近维修。",
            },
        )
        message = "请画图比较 Columbia University 与 NYU Tandon 的开间挂牌、噪音与楼房维护。"
        reply = await service.run(Ask(message=message), snapshot)
        assert reply.status == "success" and reply.visuals == ["R1"]
        assert len(reply.execution.operations) == 1
        assert "每百栋" in reply.answer and "请求总数" in reply.answer
        (h,) = reply.housing
        assert h.query.districts == [109, 107, 302]
        assert h.query.compare_311 == ["Noise - Residential", "Noise - Street/Sidewalk"]
        assert [r.metrics["violations"] for r in h.rows] == [16924, 8020, 5821]
        assert {r.borough for r in reply.rentals[0].rows} == {"BROOKLYN", "MANHATTAN"}
        with Reader(pool).snapshot() as c:
            verify(c)
            for row in h.rows:
                # Rebuild each side separately; oracle re-queries with independent SQL.
                query = Query(districts=[row.district], categories=h.query.compare_311)
                table = aggregate(c, query, "E1")
                assert independent(c, table) == 1
                assert row.metrics["requests"] == table.total
        fixture("districts", message, reply)
    finally:
        pool.dispose()


@pytest.mark.parametrize(
    "key,message,action",
    [
        ("areas", "用一张表对照五个行政区两居挂牌价和 HPD 每千套供暖违规。", {"bedrooms": [2]}),
        (
            "benchmark",
            "ZIP 11201 的 HUD SAFMR 各户型请画图，对比 FY2025、FY2026 和 FY2027。",
            {"metric": "safmr"},
        ),
        (
            "index",
            "Show a chart of the past year of ZIP 10452 ZORI and November 2026 YoY.",
            {"metric": "zori"},
        ),
        (
            "split",
            "假定月租3600美元，2人均摊，列个对比表。",
            {"metric": "split", "people": 2, "rent": 3600},
        ),
        (
            "inventory",
            "Plot monthly rental inventory for Queens from January to October 2025.",
            {"metric": "inventory", "months": 13},
        ),
        (
            "share",
            "哥大读书，预算2000美元，开间和合租两居怎么选？画预算图。",
            {"bedrooms": [0, 2], "people": 1},
        ),
        ("advantage", "洋基体育场周边租金相对本区有优势吗？我主要担心供暖。", {}),
    ],
)
async def test_verified_local_materializations(key: str, message: str, action: dict) -> None:
    housing = key in {"areas", "advantage"}
    goals = ["rentals", "housing"] if housing else ["rentals"]
    first = {"goals": goals, "rentals": [action]}
    if housing:
        first["housing"] = [
            {"group_by": ["borough" if key == "areas" else "district"], "conditions": ["heat"]}
        ]
    service = agent(
        first,
        {
            "goals": goals,
            "sources": ["R1", "H1"] if housing else ["R1"],
            "visuals": [],
            "answer": "先向房东确认供暖费用是否另付。"
            if housing
            else "Check what's included before signing."
            if key in {"inventory", "index"}
            else "看房时单独核对费用。",
        },
    )
    reply = await service.run(Ask(message=message), forbidden)
    assert reply.status == ("partial" if key == "benchmark" else "success")
    rows = reply.rentals[0].rows
    assert not reply.execution.operations
    if key != "advantage":
        assert reply.visuals == ["R1"]
    if key == "areas":
        assert len(rows) == len(reply.housing[0].rows) == 5
        check_borough_comparison(reply)
        assert {r.borough for r in rows} == {r.borough for r in reply.housing[0].rows}
        assert all(r.bedrooms == 2 and r.label == r.borough for r in rows)
    elif key == "benchmark":
        assert [r.metrics["safmr"] for r in rows] == [3800, 3990, 4370, 5470, 5950]
        assert "FY2025, FY2027" in reply.answer
    elif key == "index":
        index = series("10452", metric="zori")["values"]
        expected = [index[m] for m in sorted(index) if "2025-11" <= m <= "2026-11"]
        assert len(rows) == 13
        assert [r.metrics["zori"] for r in rows] == [
            None if v is None else float(v) for v in expected
        ]
        assert "YoY unavailable" in reply.answer and "ZIP 10452" in reply.answer
    elif key == "split":
        assert "$1,800" in reply.answer and "$21,600" in reply.answer
    elif key == "inventory":
        delta = amount("QUEENS", None, "inventory", "2025-10") - amount(
            "QUEENS", None, "inventory", "2025-01"
        )
        assert len(rows) == 10 and rows[-1].metrics["vs_first"] == delta
        assert "2025-01 → 2025-10" in reply.answer
    elif key == "share":
        check_share(reply.answer)
        assert reply.rentals[0].query.budget == 2000
    else:
        assert len(reply.rentals) == 2 and reply.housing[0].query.districts == [204]
        assert reply.rentals[1].rows[0].label == "BRONX"
        assert f"${amount('BRONX'):,.0f}" in reply.answer and "每百栋" in reply.answer
    fixture(key, message, reply)
