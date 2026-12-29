"""Offline public street search: no database, web requests or model calls."""

import gzip
import hashlib
import json
from pathlib import Path

import pytest
from pyproj import Transformer
from shapely.geometry import MultiLineString, Point

from backend.app.ai import streets
from backend.app.ai.streets import search_streets
from backend.app.schemas.geography import BOROUGHS
from scripts.public_streets import CSCL, DIGEST, RAW, districts

local = pytest.mark.skipif(not streets.INDEX.is_file(), reason="Requires reviewed OTI CSCL index")


def test_absent_and_unverified_references_fail_closed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "index.json"
    monkeypatch.setattr(streets, "INDEX", path)
    assert not search_streets("Broadway")
    path.write_text("[[],[]]")
    assert not search_streets("Broadway")


def test_alternatives_use_official_road_names_not_address_parsing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    roads = [
        ["W  67 ST", 1, [107], [-73.98, 40.77]],
        ["E  67 ST", 1, [108], [-73.96, 40.76]],
        ["3 AVE", 1, [103, 105, 106, 108], [-73.97, 40.75]],
        ["AVE N", 3, [318], [-73.93, 40.61]],
    ]
    data = json.dumps([roads, [[[1, 2], [108], [-73.96, 40.76]]]]).encode()
    path = tmp_path / "index.json"
    path.write_bytes(data)
    monkeypatch.setattr(streets, "INDEX", path)
    monkeypatch.setattr(streets, "_INDEX_DIGEST", hashlib.sha256(data).hexdigest())
    assert {p.name for p in search_streets("67th Street")} == {
        "West 67th Street",
        "East 67th Street",
    }
    assert search_streets("Avenue N")[0].name == "Avenue N"
    assert not search_streets("Avenue North")
    assert not search_streets("West 67th Street & Third Avenue")
    assert not search_streets("123 E 67th Street")
    assert not search_streets("Third Avenue, Bronx", "MANHATTAN")
    (corner,) = search_streets("Intersection of Third Avenue and 67th St, Manhattan")
    assert (corner.name, corner.district) == ("3rd Avenue & East 67th Street", 108)
    assert "anchor" not in corner.model_dump()
    assert all(str(c) not in corner.model_dump_json() for c in corner.anchor)


@local
def test_cscl_repeated_and_split_names_do_not_pick_one_side() -> None:
    assert {r.borough for r in search_streets("Main St")} == set(BOROUGHS)
    assert {r.name for r in search_streets("Fordham Road", "BRONX")} == {
        "East Fordham Road",
        "West Fordham Road",
    }
    (road,) = search_streets("Broadway", "MANHATTAN")
    assert road.kind == "street" and road.district is None
    assert road.nearby == [101, 102, 104, 105, 107, 109, 112]
    assert not search_streets("Broadway, Newark")
    assert not search_streets("123 Broadway")
    assert not search_streets("Queens Boulevard", "BRONX")
    assert not search_streets("Street")


@local
@pytest.mark.parametrize(
    ("query", "borough", "code"),
    [
        ("Flatbush Avenue at Atlantic Ave", "BROOKLYN", 302),
        ("Broadway & 116th Street", "MANHATTAN", 109),
        ("Main Street 和 Roosevelt Avenue 交叉口", "QUEENS", 407),
        ("West 42nd St / Fifth Avenue", "MANHATTAN", 105),
        ("Wall Street and Broadway", "MANHATTAN", 101),
    ],
)
def test_cscl_shared_at_grade_nodes(query: str, borough: str, code: int) -> None:
    (p,) = search_streets(query, borough)
    assert (p.kind, p.borough, p.district) == ("intersection", borough, code)
    assert "anchor" not in p.model_dump() and "OTI" in p.note


@local
def test_25d_boundary_and_distant_junctions_remain_ambiguous() -> None:
    (p,) = search_streets("Broadway & Canal Street", "Manhattan")
    assert p.district is None and p.nearby == [101, 102] and "Boundary" in p.note
    assert len(search_streets("62nd Avenue & Grand Central Parkway", "QUEENS")) == 2
    assert {p.borough for p in search_streets("Broadway & 42nd Street")} == {"MANHATTAN", "QUEENS"}


@local
def test_independent_full_geometry_not_a_midpoint_or_overpass() -> None:
    archive = RAW / "nycd_25d.zip"
    if not (archive.is_file() and CSCL.is_file()):
        pytest.skip("Requires the two reviewed local raw public layers")
    raw = gzip.decompress(CSCL.read_bytes())
    assert hashlib.sha256(raw).hexdigest() == DIGEST
    rows = json.loads(raw)
    project = Transformer.from_crs(4326, 2263, always_xy=True)
    polygons = districts(archive)

    def geometry(name: str, borough: str) -> MultiLineString:
        return MultiLineString(
            [
                list(project.itransform(part))
                for row in rows
                if row["boroughcode"] == borough and row["full_street_name"] == name
                for part in row["the_geom"]["coordinates"]
            ]
        )

    original = geometry("QUEENS BLVD", "4")
    (street,) = search_streets("Queens Boulevard")
    assert street.district is None
    assert original.distance(Point(*project.transform(*street.anchor))) < 0.001
    assert street.nearby == sorted(cd for cd, poly in polygons.items() if poly.intersects(original))
    # A 2D crossing alone would have returned a false hit here.
    assert geometry("GRAND CONC", "2").intersects(geometry("CROSS BRONX EXPY", "2"))
    assert not search_streets("Grand Concourse & Cross Bronx Expressway", "BRONX")
    (p,) = search_streets("Broadway & Canal Street", "MANHATTAN")
    point = Point(*project.transform(*p.anchor))
    assert polygons[102].covers(point)
    assert 0 < polygons[101].distance(point) * 1200 / 3937 < 1
