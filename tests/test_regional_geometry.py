"""Regional drawing index tests use miniature geometric fixtures, not live feeds."""

import json
import sqlite3
from contextlib import closing
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from shapely import box

from backend.app.api.basemap import router
from backend.app.db.edition import sha256
from backend.app.services import basemap
from scripts.atlas_geometry import initialize
from scripts.regional_geometry import index

URL = "/api/v1/research/basemap"
BORDER = dict(west=-73.74, south=40.657, east=-73.696, north=40.67, zoom=13)


@pytest.fixture
def client(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> TestClient:
    monkeypatch.setenv("CITYQUERY_RESEARCH", "1")
    monkeypatch.setattr(basemap, "ROOT", tmp_path)
    base = tmp_path / "base.sqlite"
    with closing(sqlite3.connect(base)) as db:
        initialize(db)
    (tmp_path / "index.json").write_text(json.dumps({"sha256": sha256(base)}))
    regional = tmp_path / "regional"
    regional.mkdir()
    candidate = regional / "candidate.sqlite"
    with closing(sqlite3.connect(candidate)) as db:
        initialize(db)
        db.execute("CREATE VIRTUAL TABLE overview USING rtree(id,west,east,south,north)")
        db.execute("CREATE TABLE extent(coverage BLOB, city BLOB)")
        region = box(-73.8, 40.6, -73.65, 40.72)
        city = box(-73.8, 40.6, -73.73, 40.72)
        db.execute("INSERT INTO extent VALUES (?,?)", (region.wkb, city.wkb))
        water = box(-73.72, 40.657, -73.718, 40.66)
        for low, high in ((7, 10), (11, 19)):
            for key, poly in (("water", water), ("regional_land", region.difference(water))):
                index(db, key, iter([poly.__geo_interface__["coordinates"]]), low, high)
        index(
            db,
            "roads",
            iter([{"rank": 2, "name": "Road", "path": [(-73.705, 40.66), (-73.70, 40.66)]}]),
            11,
            19,
        )
        db.commit()
    digest = sha256(candidate)
    candidate.rename(regional / f"regional-{digest[:16]}.sqlite")
    (regional / "index.json").write_text(json.dumps({"sha256": digest}))
    app = FastAPI()
    app.include_router(router)
    return TestClient(app)


def test_external_land_water_and_unsupported_are_distinct(client: TestClient) -> None:
    area = client.get(URL, params=BORDER).json()
    assert not area["land"] and area["regional_land"] and area["water"]
    assert area["roads"][0]["path"][0] == [-73.705, 40.66]
    assert "Outside NYC" in area["notes"][0]
    missing = client.get(URL, params={**BORDER, "west": -72.0, "east": -71.98}).json()
    assert not (missing["land"] or missing["regional_land"] or missing["water"])
    assert "not water" in missing["notes"][0]
    city = client.get(URL, params={**BORDER, "east": -73.735}).json()
    assert not city["notes"] and not city["water"]


def test_regional_zoom_is_bounded_and_keeps_water_without_streets(client: TestClient) -> None:
    url = "/api/v1/research/regional-basemap"
    regional = client.get(url, params={**BORDER, "zoom": 9}).json()
    assert regional["water"] and regional["regional_land"] and not regional["roads"]
    for zoom in (6, 11):
        assert client.get(url, params={**BORDER, "zoom": zoom}).status_code == 422
    assert client.get(url, params={**BORDER, "zoom": 10, "east": -69}).status_code == 422


def test_unverified_regional_image_never_served(client: TestClient) -> None:
    assert client.get(URL, params=BORDER).status_code == 200
    next((basemap.ROOT / "regional").glob("*.sqlite")).write_bytes(b"bad")
    assert client.get(URL, params=BORDER).status_code == 503


def test_lab_aggregate_requires_both_matching_editions(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = tmp_path / "atlas/base"
    monkeypatch.setattr(basemap, "ROOT", root)
    (root / "regional").mkdir(parents=True)
    (root / "regional/index.json").write_text(json.dumps({"sha256": "map1"}))
    out = tmp_path / "phase3b-geo/verified.json"
    out.parent.mkdir()
    numbers = dict(rail=24, intersections=0, samples=5, vertices=9, checked="2026-12-01T01:00:00")
    assert basemap.validation("g1") is None
    out.write_text(json.dumps(dict(**numbers, edition="g1", geometry="map1", samples_raw=[])))
    assert basemap.validation("g1") == numbers
    assert basemap.validation("g2") is None
    out.write_text(json.dumps(dict(**numbers, edition="g1", geometry="map0")))
    assert basemap.validation("g1") is None
    out.write_text("broken")
    assert basemap.validation("g1") is None


def test_region_index_rejects_coordinate_reversal(tmp_path: Path) -> None:
    with (
        closing(sqlite3.connect(tmp_path / "test.sqlite")) as db,
        pytest.raises(ValueError, match="coordinates"),
    ):
        index(
            db,
            "roads",
            iter([{"rank": 1, "name": "Road", "path": [(40.66, -73.7), (40.67, -73.7)]}]),
            11,
            19,
        )
