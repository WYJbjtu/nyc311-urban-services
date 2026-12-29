"""Small synthetic cartographic fixtures. No network, actual editions or user records."""

import json
import sqlite3
from contextlib import closing
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from backend.app.api.basemap import router
from backend.app.db.edition import sha256
from backend.app.services import basemap
from scripts.atlas_geometry import add

URL = "/api/v1/research/basemap"
BOUNDS = dict(west=-74.002, south=40.709, east=-73.998, north=40.712, zoom=16)


@pytest.fixture
def client(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> TestClient:
    monkeypatch.setenv("CITYQUERY_RESEARCH", "1")
    monkeypatch.setattr(basemap, "ROOT", tmp_path)
    path = tmp_path / "base.sqlite"
    with closing(sqlite3.connect(path)) as db:
        db.executescript("""
        CREATE TABLE features(kind TEXT, low INTEGER, high INTEGER, payload BLOB);
        CREATE VIRTUAL TABLE context USING rtree(id,west,east,south,north);
        CREATE VIRTUAL TABLE footprints USING rtree(id,west,east,south,north);
        """)
        shell = [(-74.0, 40.71), (-74.0, 40.711), (-73.999, 40.71), (-74.0, 40.71)]
        add(db, "buildings", iter([[shell]]), 16, 19)
        add(
            db,
            "roads",
            iter(
                [
                    {"path": shell[:2], "rank": 3, "name": "Minor"},
                    {"path": shell[1:3], "rank": 1, "name": "Major"},
                    {"path": [(-73.95, 40.71), (-73.95, 40.72)], "rank": 1, "name": "Outside"},
                ]
            ),
            11,
            19,
        )
        db.commit()
    (tmp_path / "index.json").write_text(json.dumps({"sha256": sha256(path)}))
    app = FastAPI()
    app.include_router(router)
    return TestClient(app)


def test_local_geometry_lod_and_scope(client: TestClient) -> None:
    result = client.get(URL, params=BOUNDS, headers={"Accept-Encoding": "gzip"})
    assert result.status_code == 200 and result.headers["Content-Encoding"] == "gzip"
    assert result.headers["Cache-Control"].startswith("private")
    assert result.headers["Cross-Origin-Resource-Policy"] == "same-origin"
    data = result.json()
    assert len(data["buildings"]) == 1 and not data["notes"]
    assert {r["name"] for r in data["roads"]} == {"Minor", "Major"}
    for zoom in [12, 13, 14, 15]:
        result = client.get(
            URL, params={**BOUNDS, "zoom": zoom}, headers={"Accept-Encoding": "identity"}
        )
        assert "Content-Encoding" not in result.headers
        assert result.json()["buildings"] == []
        assert len(result.json()["roads"]) == (1 if zoom < 14 else 2)


def test_basemap_bounded_and_research_only(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    for invalid in [
        {"zoom": 10},
        {"zoom": 20},
        {"east": -74.1},
        {"north": 40.8},
        {"south": "nan"},
        {"file": "other"},
    ]:
        assert client.get(URL, params={**BOUNDS, **invalid}).status_code == 422
    assert client.get(URL, params=[*BOUNDS.items(), ("zoom", 16)]).status_code == 422
    monkeypatch.delenv("CITYQUERY_RESEARCH")
    assert client.get(URL, params=BOUNDS).status_code == 404


def test_basemap_fail_closed(client: TestClient) -> None:
    assert client.get(URL, params=BOUNDS).status_code == 200
    (basemap.ROOT / "base.sqlite").write_bytes(b"invalid")
    assert client.get(URL, params=BOUNDS).status_code == 503
    (basemap.ROOT / "base.sqlite").unlink()
    assert client.get(URL, params=BOUNDS).status_code == 503
