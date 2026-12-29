"""Test line, passenger and station populations independently of the installed editions."""

from datetime import date
from pathlib import Path

import duckdb
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from pydantic import ValidationError

from backend.app.api import transit_history as api
from backend.app.schemas.transit_history import HistoryQuery
from backend.app.services import transit_history as history
from backend.app.services import transit_identity as identity


@pytest.fixture
def client(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> TestClient:
    path = tmp_path / "history.duckdb"
    with duckdb.connect(str(path)) as db:
        db.execute("""
            CREATE TABLE "sayj-mze2" (date DATE, mode VARCHAR, count BIGINT);
            INSERT INTO "sayj-mze2" VALUES ('2025-01-01','Subway',90), ('2025-01-01','SIR',2);
            CREATE TABLE "xfre-bxip" (month DATE, agency VARCHAR, ridership DOUBLE);
            INSERT INTO "xfre-bxip" VALUES ('2025-01-01','Subway',100),
                ('2025-02-01','Subway',40), ('2025-03-01','Subway',0),
                ('2026-01-01','Subway',95), ('2026-02-01','Subway',59),
                ('2026-03-01','Subway',12), ('2026-04-01','Subway',99),
                ('2025-04-01','Subway',30),
                ('2025-01-01','MTA Bus',12.2),('2025-01-01','NYCT Bus',11),
                ('2025-02-01','MTA Bus',49);
            CREATE TABLE "5wq4-mkjj" (transit_timestamp TIMESTAMP, transit_mode VARCHAR,
                station_complex_id VARCHAR, ridership BIGINT, transfers BIGINT);
            INSERT INTO "5wq4-mkjj" VALUES ('2025-01-03 08:00','subway','3',4,1),
                ('2025-01-04 08:00','subway','3',12,3), ('2025-01-06 08:00','subway','3',2,-1),
                ('2025-01-03 09:00','subway','3',8,0), ('2025-01-03 08:00','subway','9',21,1),
                ('2025-01-03 08:00','staten_island_railway','3',10,0);
            CREATE TABLE station_reference (station_complex_id VARCHAR, transit_mode VARCHAR,
                station_complex VARCHAR, borough VARCHAR, latitude DOUBLE, longitude DOUBLE,
                first_seen DATE,last_seen DATE);
            INSERT INTO station_reference VALUES
                ('3','subway','Old','Brooklyn',40,-74,'2025-01-01','2025-01-05'),
                ('3','subway','Current','Brooklyn',40,-74,'2025-01-06','2025-01-10'),
                ('9','subway','Unmatched','Queens',41,-73,'2025-01-01','2025-01-10');
            CREATE TABLE "gxb3-akrn" (transit_timestamp TIMESTAMP, bus_route VARCHAR,
                ridership BIGINT, transfers BIGINT);
            INSERT INTO "gxb3-akrn" VALUES ('2025-01-03 08:00','Q06',99,2),
                ('2025-01-03 08:00','Q52+',11,2), ('2025-01-03 08:00','Q53+',5,1);
            CREATE TABLE "r7qk-6tcy" (month DATE,line VARCHAR,period VARCHAR,
                num_passengers DOUBLE, customer_journey_time DOUBLE,
                additional_platform_time DOUBLE, additional_train_time DOUBLE);
            INSERT INTO "r7qk-6tcy" VALUES ('2025-01-01','7','peak',900,0.89,2.5,-0.8),
                ('2025-01-01','7','offpeak',600,0.9,2.6,0.5),
                ('2025-01-01','F','peak',500,0.97,1.7,0.6);
            CREATE TABLE "8mkn-d32t" (month DATE,route_id VARCHAR,period VARCHAR,
                number_of_customers DOUBLE,customer_journey_time DOUBLE,
                additional_bus_stop_time DOUBLE,additional_travel_time DOUBLE,
                borough VARCHAR,trip_type VARCHAR);
            INSERT INTO "8mkn-d32t" VALUES ('2025-01-01','Q6','Off-Peak',24,0.6,2,1,
                'Queens','LCL/LTD');
            CREATE TABLE "f6rf-2a3t" (month DATE,line VARCHAR,day_type DOUBLE,
                terminal_on_time_performance DOUBLE,num_sched_trips DOUBLE);
            INSERT INTO "f6rf-2a3t" VALUES ('2025-01-01','7',1,0.5,10),
                ('2025-01-01','7',2,0.4,5);
            CREATE TABLE "ereg-mcvp" (month DATE,line VARCHAR,day_type DOUBLE,
                category VARCHAR,count DOUBLE);
            INSERT INTO "ereg-mcvp" VALUES ('2025-02-01',NULL,1,'Signals',1),
                ('2025-01-01','7',1,'Track',1);
            CREATE TABLE "6kq9-5ikh" (month DATE,branch_line VARCHAR,otp DOUBLE);
            INSERT INTO "6kq9-5ikh" VALUES ('2025-01-01','Babylon',0.93),
                ('2025-01-01','System Total',0.9);
        """)
        sources = [
            dict(id=k, first="2025-01-01", last="2026-04-01")
            for (k,) in db.execute("SHOW TABLES").fetchall()
            if k != "station_reference"
        ]
    static = identity.Identity(
        complexes={
            "3": [
                dict(
                    id="subway:A", mode="subway", lat=40, lon=-74, borough="BROOKLYN", district=305
                ),
                dict(
                    id="subway:B", mode="subway", lat=40, lon=-74, borough="BROOKLYN", district=305
                ),
            ]
        },
        parents={"subway:AN": "subway:A", "subway:A": "subway:A", "subway:B": "subway:B"},
        routes={("bus", "Q06"): ["mtabs:Q06"], ("subway", "7"): ["subway:7", "subway:7X"]},
        labels={
            ("bus", "Q06"): {"Q6"},
            ("subway", "7X"): {"7"},
            ("lirr", "BABYLON BRANCH"): {"BABYLON"},
        },
        platforms=1,
        missing_platforms=[],
        entrances=2,
        entrance_conflicts=["Q:8"],
    )
    monkeypatch.setattr(
        history, "_edition", lambda: (path, {"edition": "test", "sources": sources})
    )
    monkeypatch.setattr(history, "_today", lambda: date(2026, 4, 20))
    monkeypatch.setattr(history.transit_store, "active", lambda: tmp_path)
    monkeypatch.setattr(identity, "network", lambda _: static)
    app = FastAPI()
    app.include_router(api.router)
    return TestClient(app)


def test_monthly_and_matched_years(client: TestClient) -> None:
    assert history.analyze(kind="daily")["rows"] == [{"date": "2025-01-01", "value": 90}]
    assert history.analyze(kind="monthly", mode="bus")["rows"] == [
        {"date": "2025-01-01", "value": 23.2}
    ]
    pairs = history.analyze(kind="yoy", start="2026-01-01", end="2026-03-23", limit=1)
    assert pairs["total"] == 2
    assert pairs["rows"][0]["change_pct"] == 47.5
    # Change in matched totals, not the mean of the two monthly percentages.
    assert pairs["summary"] == {"months": 2, "value": 154, "prior": 140, "change_pct": 10}
    latest = history.analyze(kind="yoy")["rows"][0]
    assert latest["date"] == "2026-03-01" and latest["change_pct"] is None


def test_verified_image_invalidated_by_replacement(tmp_path: Path) -> None:
    file = tmp_path / "history.duckdb"
    file.write_bytes(b"first image")
    expected = history.sha256(file)
    history._verify(file, expected, history.stamp(file))
    file.write_bytes(b"new, unverified image")
    with pytest.raises(OSError, match="Unverified MTA"):
        history._verify(file, expected, history.stamp(file))


def test_station_crosswalk_no_fanout(client: TestClient) -> None:
    result = client.get("/history?kind=station&station=subway:B,subway:AN&district=305")
    assert result.status_code == 200
    (row,) = result.json()["rows"]
    assert (row["station"], row["complex_id"], row["name"]) == ("subway:B", "3", "Current")
    assert row["value"] == 26 and row["transfers"] == 3 and row["days"] == 3
    (unmapped,) = history.analyze(kind="station", borough="Queens")["rows"]
    assert unmapped["value"] == 21 and not unmapped["matched"]
    assert not history.analyze(kind="station", station="subway:UNKNOWN")["rows"]
    assert history.analyze(kind="station", mode="sir")["rows"][0]["value"] == 10


def test_time_bins_and_raw_subset(client: TestClient) -> None:
    results = history.analyze(kind="profile", station="subway:A", hour=8)
    assert [(r["day"], r["average"], r["days"]) for r in results["rows"]] == [
        ("weekday", 3, 2),
        ("weekend", 12, 1),
    ]
    station = history.analyze(
        kind="station", hour=8, day="weekday", district=305, start="2025-01-06", end="2025-01-06"
    )
    assert station["rows"][0]["transfers"] == -1
    assert station["rows"][0]["value"] == 2
    assert history.analyze(kind="bus", route="Q6")["rows"][0]["value"] == 99
    assert history.analyze(kind="bus", route="Q52+")["total"] == 2
    assert history.analyze(kind="profile", mode="bus", route="Q53+")["rows"][0]["value"] == 16


def test_native_populations_stable_pages(client: TestClient) -> None:
    a = history.analyze(kind="reliability", route="7X,F", limit=1)
    b = history.analyze(kind="reliability", route="7,F", limit=1, offset=1)
    assert (a["total"], a["unit"], a["better"]) == (2, "percent", "higher")
    assert (a["rows"][0]["value"], b["rows"][0]["value"]) == (89, 97)
    assert history.analyze(kind="reliability", limit=1, offset=2)["total"] == 2
    assert (
        history.analyze(kind="reliability", route="7", metric="journey")["rows"][0]["value"] == 1.7
    )
    otp = history.analyze(kind="reliability", route="7", metric="otp", day="weekend")
    assert (otp["rows"][0]["value"], otp["rows"][0]["population"]) == (40, 5)
    major = history.analyze(kind="reliability", metric="major")["rows"]
    assert major[0]["route"] is None and not major[0]["matched"]
    assert major[1]["route"] == "7" and major[1]["category"] == "Track"
    bus = history.analyze(
        kind="reliability", mode="bus", route="Q06", metric="wait", period="offpeak"
    )
    assert bus["rows"][0]["value"] == 2 and bus["better"] == "lower"
    rail = history.analyze(kind="reliability", mode="lirr", route="Babylon Branch")
    assert rail["rows"][0]["value"] == 93 and rail["total"] == 1


def test_coverage_and_contract(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    status = client.get("/history/status").json()
    assert (
        status["available"]
        and next(x for x in status["matching"] if x["kind"] == "station")["matched"] == 1
    )
    assert client.get("/history?kind=station&select=routes").status_code == 422
    assert client.get("/history?kind=station&route=F").status_code == 422
    monkeypatch.setattr(history, "_edition", lambda: (_ for _ in ()).throw(OSError()))
    assert not client.get("/history/status").json()["available"]
    assert client.get("/history?kind=monthly").status_code == 503


@pytest.mark.parametrize(
    "criteria",
    [
        dict(kind="monthly", district=412),
        dict(kind="station", hour=24),
        dict(kind="station", borough="Bronx", district=301),
        dict(kind="bus", mode="subway"),
        dict(kind="daily", limit=501),
        dict(kind="reliability", station="subway:101"),
        dict(kind="reliability", day="weekend"),
        dict(kind="reliability", mode="bus", metric="otp"),
        dict(kind="reliability", metric="incidents", period="peak"),
        dict(kind="reliability", route="A');DROP TABLE trips;"),
        dict(kind="profile", start="2025-03-01", end="2025-01-01"),
        dict(kind="yoy", start="2025-02-31"),
        dict(kind="monthly", start="1750099200"),
    ],
)
def test_reject_inapplicable_or_unbounded_inputs(criteria: dict) -> None:
    with pytest.raises(ValidationError):
        HistoryQuery.model_validate(criteria)
