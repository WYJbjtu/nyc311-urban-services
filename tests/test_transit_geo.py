"""Tiny GTFS + district fixtures; no external data, accepted editions or provider calls."""

from contextlib import closing
from pathlib import Path
from types import SimpleNamespace

import duckdb
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from shapely import box

from backend.app.api.transit import router
from backend.app.services import transit_geo as geo
from backend.app.services import transit_store
from scripts import transit_geo as builder

BASE = "/api/v1/transit/"
DAY = "2026-01-02"
RECT = dict(west=-74.002, east=-73.997, south=40.708, north=40.713)


@pytest.fixture
def atlas(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> TestClient:
    monkeypatch.setenv("CITYQUERY_RESEARCH", "1")
    monkeypatch.setattr(transit_store, "active", lambda: tmp_path)
    monkeypatch.setattr(transit_store, "status", lambda: {"default_date": DAY})
    monkeypatch.setattr(
        geo,
        "services",
        lambda _, d: {
            ("supplement" if d.isoformat() == DAY else "subway", "W"),
            ("brooklyn", "W"),
            ("mtabs", "W"),
            ("ferry", "W"),
        },
    )
    poly = box(-74.01, 40.7, -73.99, 40.72)
    area = SimpleNamespace(
        projection=SimpleNamespace(transform=lambda x, y: (x, y)),
        districts={101: poly},
        polygons={"South": poly},
        data={"borough": {"South": ["MANHATTAN"]}},
    )
    monkeypatch.setattr(builder, "boundaries", lambda: area)
    monkeypatch.setattr(builder, "_layer", lambda _: area)
    with closing(duckdb.connect(str(tmp_path / "gtfs.duckdb"))) as db:
        db.execute("""
        CREATE TABLE stops(feed TEXT,stop_id TEXT,stop_name TEXT,stop_lon DOUBLE,stop_lat DOUBLE,
                           parent_station TEXT,location_type TEXT,wheelchair_boarding TEXT);
        INSERT INTO stops VALUES
           ('subway','A','Hall',-74,40.71,NULL,'1',NULL),
           ('subway','AN','Hall',-74,40.71,'A','0',NULL),
           ('subway','B','East',-73.999,40.71,NULL,'1',NULL),
           ('subway','BN','East',-73.999,40.71,'B','0',NULL);
        INSERT INTO stops SELECT 'supplement',* EXCLUDE(feed) FROM stops;
        INSERT INTO stops VALUES ('mnr','11','Yard',-74,40.711,NULL,'0',NULL),
                                ('brooklyn','11','Bus',-74,40.711,NULL,'0',NULL),
                                ('mtabs','11','Bus',-74,40.711,NULL,'0',NULL),
                                ('ferry','11','Beach',-74,40.711,NULL,'0','1');
        CREATE TABLE stations AS SELECT 'A' AS gtfs_stop_id,'Hall' AS stop_name,
           '1' AS complex_id,'2' AS ada,'West only' AS ada_notes,'IRT' AS division;
        CREATE TABLE complexes AS SELECT '1' AS complex_id,'Hall-East' AS complex_name;
        CREATE TABLE entrances AS SELECT 'A; B' AS gtfs_stop_id,-74 AS entrance_longitude,
            40.7105 AS entrance_latitude,'Hall' AS stop_name,'Stair' AS entrance_type,
            'YES' AS entry_allowed;
        CREATE TABLE transfers AS SELECT 'supplement' AS feed,'A' AS from_stop_id,
           'B' AS to_stop_id,'180' AS min_transfer_time,'2' AS transfer_type,
           NULL AS from_trip_id,NULL AS to_trip_id;
        CREATE TABLE routes(feed TEXT,route_id TEXT,route_short_name TEXT,route_long_name TEXT,
                            route_type TEXT);
        INSERT INTO routes VALUES ('subway','1','1','Local','1'),
          ('supplement','2','2','Changed','1'), ('brooklyn','3','B1','New','3'),
          ('mtabs','4','B2','Old','3'),('ferry','RES','RES','Shuttle','3'),
          ('mnr','5',NULL,'Rail','2');
        CREATE TABLE calendar AS SELECT DISTINCT feed,'W' AS service_id,'1' AS monday,
            '1' AS tuesday,'1' AS wednesday,'1' AS thursday,'1' AS friday FROM routes;
        CREATE TABLE calendar_dates(feed TEXT, service_id TEXT, date TEXT, exception_type TEXT);
        CREATE TABLE trips AS SELECT feed,route_id,'same' AS trip_id,'W' AS service_id,
            'S' AS shape_id,NULL::TEXT AS trip_headsign FROM routes;
        CREATE TABLE stop_times AS SELECT feed,'same' AS trip_id,stop_id,
           CASE WHEN stop_id='BN' THEN 2 ELSE 1 END AS stop_sequence,
           NULL::TEXT AS pickup_type,NULL::TEXT AS drop_off_type,NULL::TEXT AS stop_headsign
           FROM stops WHERE location_type='0';
        UPDATE stop_times SET pickup_type='1',drop_off_type='1' WHERE feed='mnr';
        CREATE TABLE shapes AS SELECT feed,'S' AS shape_id,vertex AS shape_pt_sequence,
            -74.01 + vertex*0.02 AS shape_pt_lon,40.71 AS shape_pt_lat
            FROM routes CROSS JOIN range(2) AS t(vertex);
        """)
    meta = builder.build(tmp_path)
    assert meta["atlas_stops"] == 5 and meta["sampled_ntas"] == 1
    app = FastAPI()
    app.include_router(router)
    return TestClient(app)


def test_service_edition_transfer_access_and_shared_entrance(atlas: TestClient) -> None:
    details = atlas.get(BASE + "station", params={"id": "subway:A"}).json()
    assert details["routes"] == ["2"] and details["feed"] == "supplement"
    assert details["entrances"] == 1 and details["accessible"] == "Partial ADA access · West only"
    assert details["directions"] == ["2 → East"]
    assert details["transfers"] == ["East · 2 · 3 min minimum"]
    regular = atlas.get(BASE + "station", params={"id": "subway:A", "date": "2026-01-06"}).json()
    assert regular["routes"] == ["1"] and regular["transfers"] == []
    (sample,) = geo.anchors(transit_store.active())
    assert sample["area"] == "South" and sample["district"] == 101 and sample["mode"] == "subway"


def test_spatial_dedup_route_filter_and_lod(atlas: TestClient) -> None:
    bus = atlas.get(BASE + "search", params={"mode": "bus"}).json()["places"]
    assert len(bus) == 2
    assert {p["id"]: p["routes"] for p in bus} == {"brooklyn:11": ["B1", "B2"], "ferry:11": ["RES"]}
    near = atlas.get(BASE + "nearby", params={"id": "subway:A", "radius": 100}).json()
    assert {p["id"] for p in near["places"]} == {"subway:A", "subway:B"}
    assert "not walking" in near["note"]
    for z in [10, 12, 16]:
        r = atlas.get(BASE + "map", params={**RECT, "zoom": z})
        assert r.status_code == 200 and r.headers["Content-Encoding"] == "gzip"
        view = r.json()
        assert len(view["entrances"]) == int(z == 16)
        assert len(view["places"]) == {10: 1, 12: 2, 16: 4}[z]
        assert view["lines"] == [
            {
                "mode": "subway",
                "route": "2",
                "points": [[RECT["west"], 40.71], [RECT["east"], 40.71]],
            }
        ]
    selected = atlas.get(BASE + "map", params={**RECT, "zoom": 12, "route": "b2"}).json()
    assert [p["id"] for p in selected["places"]] == ["brooklyn:11"]
    assert selected["lines"][0]["route"] == "B2"


def test_selected_route_order_is_a_published_trip_not_a_sorted_station_list(
    atlas: TestClient,
) -> None:
    result = atlas.get(BASE + "map", params={**RECT, "zoom": 12, "route": "2"}).json()
    assert result["patterns"] == [
        {"ids": ["subway:A", "subway:B"], "from": "Hall", "to": "East", "trips": 1}
    ]
    assert next(p for p in result["places"] if p["id"] == "subway:A")["complex_id"] == "1"
    assert (
        atlas.get(BASE + "map", params={**RECT, "zoom": 12, "route": "1"}).json()["patterns"] == []
    )
    bus = atlas.get(BASE + "map", params={**RECT, "zoom": 12, "route": "B2"}).json()
    assert bus["patterns"][0]["ids"] == ["brooklyn:11"]


def test_landing_display_does_not_move_piers_or_transfer_wrong_district() -> None:
    pier = dict(
        id="ferry:18",
        name="Greenpoint",
        lon=-73.963617,
        lat=40.731365,
        borough="MANHATTAN",
        district=106,
    )
    corrected = geo._display(pier)
    assert (corrected["lon"], corrected["lat"]) == (pier["lon"], pier["lat"])
    assert corrected["borough"] == "BROOKLYN" and "district" not in corrected
    assert pier["district"] == 106
    renamed = {**pier, "name": "Replacement"}
    assert geo._display(renamed) is renamed


def test_public_id_and_transport_query_boundaries(
    atlas: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    site = geo.resolve(transit_store.active(), "Columbia University")
    assert "outside gate" in site["name"]
    assert geo.resolve(transit_store.active(), "Columbia University Manhattan") == site
    with pytest.raises(geo.UnresolvedPlace):
        geo.resolve(transit_store.active(), "Columbia University Queens")
    assert atlas.get(BASE + "search", params={"q": site["id"]}).json()["places"] == [site]
    for q in [{"lat": 40.7}, {"mode": "flight"}, {"date": "2026-02-29"}]:
        assert atlas.get(BASE + "search", params=q).status_code == 422
    assert atlas.get(BASE + "map", params={**RECT, "zoom": 19, "east": -71}).status_code == 422
    assert atlas.get(BASE + "nearby?id=unknown").status_code == 422
    assert atlas.get(BASE + "station?id=mnr:11").status_code == 422
    assert geo.resolve(transit_store.active(), "Hall subway station")["id"] == "subway:A"
    assert atlas.get(BASE + "search?q=foo&q=bar").status_code == 422
    monkeypatch.delenv("CITYQUERY_RESEARCH")
    assert atlas.get(BASE + "search").status_code == 404
