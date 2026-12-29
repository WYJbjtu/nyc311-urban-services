"""Public landmarks only; no network or 311 request records used in these tests."""

import hashlib
import json
from pathlib import Path

import pytest
from shapely.geometry import Point, shape

from backend.app.ai.places import ALIASES, find_places
from backend.app.schemas.geography import BOROUGHS, DISTRICTS

ROOT = Path(__file__).resolve().parents[1]


@pytest.mark.parametrize(
    "question",
    [
        "我想在洋基体育场附近居住，这里有什么城市问题吗？",
        "What urban issues are reported near Yankee Stadium?",
        "Yankee-Stadium 附近的噪音多吗？",
        "我想搬到洋基球場附近",
        "ＮＹＣ洋基球场，附近投诉情况如何？",
        "How about YANKEES Stadium?",
        "洋基体育场 / Yankee Stadium",
    ],
)
def test_yankee_stadium_is_the_public_venue_not_a_nearby_named_stop(question: str) -> None:
    (place,) = find_places(question)
    assert (place.name, place.borough, place.district) == ("Yankee Stadium", "BRONX", 204)
    assert (place.lon, place.lat) == (-73.926506871433, 40.829653739724)
    assert "not a radius" in place.note


@pytest.mark.parametrize(
    ("query", "borough", "district"),
    [
        ("时代广场周边的噪音问题明显吗？", "MANHATTAN", 105),
        ("TIMES SQ.", "MANHATTAN", 105),
        ("時報廣場", "MANHATTAN", 105),
        ("Columbia University", "MANHATTAN", 109),
        ("美国自然历史博物馆", "MANHATTAN", 107),
        ("哥伦比亚大学", "MANHATTAN", 109),
        ("NYU Tandon", "BROOKLYN", 302),
        ("Queensboro Plaza subway station", "QUEENS", 402),
        ("法拉盛地铁站", "QUEENS", 407),
        ("Diversity Plaza", "QUEENS", 403),
        ("Alice Austen House Museum", "STATEN ISLAND", 501),
        ("Barclays Center", "BROOKLYN", 302),
        ("Forest Hills Stadium", "QUEENS", 406),
        ("学术讨论：中央公园附近主要有哪些城市问题？", "MANHATTAN", None),
        ("Citi Field", "QUEENS", None),
        ("Union Square", "MANHATTAN", None),
    ],
)
def test_public_index_serves_beyond_examples(
    query: str, borough: str, district: int | None
) -> None:
    (place,) = find_places(query)
    assert (place.borough, place.district) == (borough, district)
    if district is None:
        assert "broader borough" in place.note


def test_overlaps_collisions_and_ambiguous_places() -> None:
    assert [p.name for p in find_places("中央公园动物园和时代广场，再说一次时代广场")] == [
        "Central Park Zoo",
        "Times Square",
    ]
    assert find_places("What about Yankee Stadium subway station?")[0].name.startswith("161 St")
    assert not find_places("Canal Street station")  # multiple different subway points
    assert not find_places("Fulton Street station")
    assert find_places("Brooklyn Fulton Street station")[0].district == 302
    assert not find_places("Central Park West")  # street, not park
    assert not find_places("Fulton St")  # a street does not imply a particular subway station
    assert not find_places("notYankee Stadium")
    assert not find_places("Brooklyn Bridge")  # a crossing, not one supported borough
    assert not find_places("Imaginary stadium")
    assert not find_places("St. John’s University")  # two campuses with similar names


def test_overlay_cross_checks_bundled_community_district_schematic() -> None:
    outlines = json.loads((ROOT / "frontend/public/geography/nyc-districts.geojson").read_text())
    for place in find_places("Central Park, Yankee Stadium and Times Square"):
        point = Point(place.lon, place.lat)
        features = [
            f["properties"] for f in outlines["features"] if shape(f["geometry"]).covers(point)
        ]
        assert {f["borough"] for f in features} == {place.borough}
        assert {f["district"] for f in features} == {None, place.district}


def test_reviewed_reference_index() -> None:
    raw = (ROOT / "backend/app/ai/public_landmarks.json").read_bytes()
    assert (
        hashlib.sha256(raw).hexdigest()
        == "43c0b56e96572e6b3cc59529b7d1701f15e95e15779fc0e165f477b5eadf867c"
    )
    rows = json.loads(raw)
    assert len(rows) == 654
    assert ALIASES.keys() <= {r[1] for r in rows}
    assert {BOROUGHS[code // 100 - 1] for *_, code in rows} == set(BOROUGHS)
    assert sum(code in DISTRICTS and source != "dot:multiple" for source, *_, code in rows) == 618
    assert ("atlas", "Central Park", 164) in {
        (source, name, code) for source, name, *_, code in rows
    }
