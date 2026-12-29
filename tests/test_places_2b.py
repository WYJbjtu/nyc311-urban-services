"""Approved public entities only. No geocoder, request rows or external model calls."""

import hashlib
import json

import pytest
import shapefile
from pyproj import Transformer
from shapely.geometry import Point, shape

from backend.app.ai.geography import public_areas
from backend.app.ai.places import find_places
from backend.app.ai.privacy import public_question
from backend.app.schemas.geography import DISTRICTS
from scripts.places import RAW, REVIEWED


@pytest.mark.parametrize(
    ("text", "name"),
    [
        ("纽约大都会主场", "Citi Field"),
        ("大都会球场", "Citi Field"),
        ("紐約大都會隊的主場", "Citi Field"),
        ("Mets home stadium", "Citi Field"),
        ("New York Mets’ home field", "Citi Field"),
        ("那Mets主场呢？", "Citi Field"),
        ("Ｃｉｔｉ　Ｆｉｅｌｄ", "Citi Field"),
        ("那洋基主场呢？", "Yankee Stadium"),
        ("紐約揚基隊主場", "Yankee Stadium"),
        ("Yankees ballpark", "Yankee Stadium"),
        ("home of the New York Yankees", "Yankee Stadium"),
        ("Staten Island Yankees Stadium", "Staten Island Yankees Stadium"),
        ("Yankee Stadium subway station", "161 St-Yankee Stadium station"),
        ("Mets-Willets Point station", "Mets-Willets Point station"),
        ("大都会艺术博物馆", "Metropolitan Museum of Art"),
    ],
)
def test_home_venue_references_require_context(text: str, name: str) -> None:
    assert public_question(text)
    (place,) = find_places(text)
    assert place.name == name


def test_neither_bare_team_nor_unrelated_name_is_a_verified_venue() -> None:
    for q in ("Mets", "纽约大都会队与洋基队", "大都会人寿体育场", "The Mets won a home game"):
        assert not find_places(q)
    assert not public_question("我的住址是123 Main St，想搬去洋基主场")


def test_home_venue_turn_changes_anchor_not_disclosure_scope() -> None:
    first = "我想知道纽约大都会主场附近租房的话，这里的城市问题主要是什么，气温和降水咋样？"
    assert public_question(first)
    (mets,) = public_areas(first, [])
    assert (mets.name, mets.borough, mets.district) == ("Citi Field", "QUEENS", None)
    assert "None contains" in mets.note and "broader borough" in mets.note
    (yankees,) = public_areas("那洋基主场呢？", [mets])
    assert (yankees.name, yankees.borough, yankees.district) == ("Yankee Stadium", "BRONX", 204)
    assert mets.anchor != yankees.anchor
    for place in (mets, yankees):
        assert "anchor" not in place.model_dump()
        assert all(str(v) not in place.model_dump_json() for v in place.anchor)
    assert [p.name for p in find_places("大都会球场、洋基主场和 Citi Field")] == [
        "Citi Field",
        "Yankee Stadium",
    ]


def test_commonplace_points_against_full_dcp_25d_districts() -> None:
    """Optional offline acceptance check on the pinned Phase 2A raw public layers."""
    path = RAW / "nycd_25d.zip"
    oti = RAW / "oti.json"
    if not path.is_file() or not oti.is_file():
        pytest.skip("Requires the Phase 2A public geography inputs, not a live network")
    for file in (path, oti):
        assert hashlib.sha256(file.read_bytes()).hexdigest() == REVIEWED[file.name]
    catalog = {row["placeid"]: row for row in json.loads(oti.read_bytes())}
    with shapefile.Reader(str(path)) as archive:
        polygons = {
            int(rec.record.BoroCD): shape(rec.shape.__geo_interface__)
            for rec in archive.iterShapeRecords()
        }
    assert len(polygons) == 71
    projected = Transformer.from_crs(4326, 2263, always_xy=True)
    metres_per_foot = 1200 / 3937  # US survey feet, DCP 25D
    for key, query, code, edge_m in (
        ("1012784", "Mets home stadium", 481, 39.85),
        ("14787", "洋基主场", 204, 568.06),
    ):
        record = catalog[key]
        (venue,) = find_places(query)
        assert record["feature_name"] == venue.name.upper()
        assert int(record["boroughcode"]) == code // 100
        lon, lat = record["the_geom"]["coordinates"]
        assert (venue.lon, venue.lat) == (lon, lat)
        p = Point(*projected.transform(lon, lat))
        assert [cd for cd, polygon in polygons.items() if polygon.covers(p)] == [code]
        assert polygons[code].boundary.distance(p) * metres_per_foot == pytest.approx(
            edge_m, abs=0.01
        )
        if code == 481:
            assert code not in DISTRICTS and venue.district is None
            nearest = sorted(DISTRICTS, key=lambda cd: polygons[cd].distance(p))[:3]
            assert nearest == [407, 403, 404]
            assert [polygons[cd].distance(p) * metres_per_foot for cd in nearest] == pytest.approx(
                [39.85, 591.09, 813.14], abs=0.01
            )
            assert ", ".join(str(cd % 100) for cd in nearest) in venue.note
        else:
            assert code in DISTRICTS and venue.district == code
