"""Public directory regressions. Real source checks are local and never fetch a fixture."""

import hashlib
import json
from pathlib import Path

import pytest
from pyproj import Transformer
from shapely.geometry import Point

from backend.app.ai import discovery
from backend.app.ai.discovery import DIRECTORY, search_public
from backend.app.ai.places import find_places
from backend.app.schemas.geography import BOROUGHS, DISTRICTS
from scripts.acs_geography import RAW
from scripts.public_discovery import public_name, verified

local = pytest.mark.skipif(not DIRECTORY.exists(), reason="local public directory not built")
boundaries = pytest.mark.skipif(
    not (RAW / "nycd_25d.zip").exists(), reason="DCP 25D reference not installed"
)


def test_missing_or_modified_directory_is_not_used(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    path = tmp_path / "places.json"
    monkeypatch.setattr(discovery, "DIRECTORY", path)
    discovery._index.cache_clear()
    try:
        assert search_public("Example Park") == []
        path.write_text("not trusted JSON")
        discovery._index.cache_clear()
        assert search_public("Example Park") == []
    finally:
        discovery._index.cache_clear()


def test_new_public_directory_rows_need_no_handwritten_alias(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    path = tmp_path / "places.json"
    sites = [
        dict(
            name=f"Sample University {branch} Campus",
            borough=borough,
            district=code,
            kind="point",
            note="Fixture",
            aliases=[],
            reference="private-build-id",
            anchor=[0, 0],
        )
        for branch, borough, code in [("West", "QUEENS", 401), ("South", "BROOKLYN", 302)]
    ]
    path.write_text(json.dumps(sites))
    monkeypatch.setattr(discovery, "DIRECTORY", path)
    monkeypatch.setattr(discovery, "REVIEWED", hashlib.sha256(path.read_bytes()).hexdigest())
    discovery._index.cache_clear()
    try:
        assert len(search_public("Sample Univ.")) == 2
        assert search_public("Sample University", "Queens")[0].district == 401
        assert search_public("Sample West")[0].district == 401
        assert search_public("Sample University North Campus") == []
        assert search_public("Sample University, Queens", "BROOKLYN") == []
    finally:
        discovery._index.cache_clear()


@pytest.mark.parametrize(
    "label", ["Example University 42 Main St", "33 Example Avenue", "College Residence Hall"]
)
def test_address_like_or_private_names_excluded(label: str) -> None:
    assert not public_name(label)


@local
@pytest.mark.parametrize(
    "name, kind, code",
    [
        ("College of Staten Island", "point", 502),
        ("College of Staten Island St. George", "point", 501),
        ("Mt. Sinai Hospital", "point", 111),
        ("Barnard College", "point", 109),
        ("Pratt Institute", "point", 302),
        ("Maimonides Medical Center", "point", 312),
        ("Queensborough Community College", "point", 411),
        ("Socrates Sculpture Park", "area", 401),
        ("DUMBO", "neighborhood", 302),
        ("Morningside Heights", "neighborhood", 109),
        ("Williamsburg", "neighborhood", 301),
        ("City Hall", "point", 101),
    ],
)
def test_places_absent_from_the_original_point_catalogue(name: str, kind: str, code: int) -> None:
    assert find_places(name) == []
    (place,) = search_public(name)
    assert (place.kind, place.district) == (kind, code)
    assert place.borough == DISTRICTS[code][0]
    assert not {"anchor", "reference", "aliases"} & place.model_dump().keys()


@local
def test_missing_campus_word_and_shorter_name() -> None:
    assert {p.district for p in search_public("Fordham University")} == {206, 107}
    assert search_public("Fordham University Rose Hill")[0].district == 206
    assert search_public("Fordham University, Manhattan")[0].district == 107
    assert search_public("Fordham Rose Hill", "MANHATTAN") == []
    assert search_public("MoMA PS1")[0].district == 402
    assert search_public("NYU Tandon")[0].label.endswith("Brooklyn Community District 2")


@local
def test_multiple_sites_and_names_are_not_collapsed() -> None:
    assert {p.borough for p in search_public("Murray Hill")} == {"QUEENS", "MANHATTAN"}
    assert {p.kind for p in search_public("Sunset Park")} == {"area", "neighborhood"}
    assert {p.district for p in search_public("Staten Island University Hospital")} == {502, 503}
    assert len(search_public("Mount Sinai")) > 1
    assert "Partial" not in search_public("Mount Sinai Hospital")[0].note
    assert search_public("Murray Hill", "QUEENS")[0].borough == "QUEENS"


@local
@pytest.mark.parametrize(
    "term",
    [
        "",
        "hospital",
        "123 Main Street",
        "Newark Liberty International Airport",
        "Boston University",
        "Mount Sinai Hospital, Toronto",
        "College of Staten Island Mars",
    ],
)
def test_unknown_or_private_reference_never_drops_qualifiers(term: str) -> None:
    assert not search_public(term)


@local
@boundaries
@pytest.mark.parametrize(
    "term, special, neighbors",
    [("JFK Airport", 483, {410, 413}), ("La Guardia Airport", 480, {401, 403})],
)
def test_airports_use_actual_special_polygon_and_shared_edges(
    term: str, special: int, neighbors: set[int]
) -> None:
    (place,) = search_public(term)
    assert place.kind == "area" and place.district is None
    districts = {row["BoroCD"]: geom for row, geom in verified("district")}
    geom = districts[special]
    project = Transformer.from_crs(4326, 2263, always_xy=True)
    assert geom.covers(Point(project.transform(*place.anchor)))
    actual = {cd for cd in DISTRICTS if geom.intersection(districts[cd]).length > 0}
    assert actual == neighbors == set(place.nearby)
    if term.startswith("JFK"):
        assert "Howard Beach" in place.note and "Rosedale" in place.note
        assert search_public("JFK")[0] == search_public(place.name)[0] == place


@local
@boundaries
def test_whole_directory_geographic_and_privacy_invariants() -> None:
    districts = {row["BoroCD"]: geom for row, geom in verified("district")}
    project = Transformer.from_crs(4326, 2263, always_xy=True)
    for row in json.loads(DIRECTORY.read_bytes()):
        assert all(public_name(s) for s in (row["name"], *row["aliases"]))
        assert row["borough"] in BOROUGHS
        assert all(DISTRICTS[cd][0] == row["borough"] for cd in row["nearby"])
        if code := row["district"]:
            assert code in DISTRICTS and DISTRICTS[code][0] == row["borough"]
            assert not row["nearby"]
            assert districts[code].covers(Point(project.transform(*row["anchor"])))
