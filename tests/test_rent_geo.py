"""Offline spatial validation, including direct checks against the two official raw layers."""

import hashlib
import json
from pathlib import Path

import pytest
import shapefile
from pyproj import Transformer
from shapely import STRtree, from_geojson
from shapely.geometry import Point, box, shape

from backend.app.ai import geosearch
from backend.app.ai import rent_geo as geo
from backend.app.ai.geography import PublicArea
from backend.app.ai.place_tools import PlaceSearch, search
from backend.app.schemas.geography import BOROUGHS, DISTRICTS
from scripts import rent_geo as ingest
from scripts.acs_geography import RAW

local = pytest.mark.skipif(not (geo.ROOT / "accepted.json").is_file(), reason="Local ZCTA edition")


def test_point_ties_and_containment_gap(monkeypatch: pytest.MonkeyPatch) -> None:
    projection = Transformer.from_crs(4326, 2263, always_xy=True)
    p = PublicArea(
        name="Sample Hall",
        kind="point",
        borough="MANHATTAN",
        district=105,
        note="Synthetic public anchor",
        anchor=(-73.98, 40.75),
    )
    x, y = projection.transform(*p.anchor)
    shapes = {
        "10000": box(x, y - 2000, x + 5, y + 2000),
        "10001": box(x - 1900, y - 2000, x, y + 2000),
        "10002": box(x + 5, y - 2000, x + 2005, y + 2000),
        "10003": box(x - 2000, y - 2000, x - 1900, y + 2000),
    }
    layer = geo._Layer({"borough": {k: [p.borough] for k in shapes}}, shapes, projection)
    monkeypatch.setattr(geo, "_layer", lambda kind: layer)
    assert geo.candidates(p) == ["10001", "10000", "10002"]
    assert not geo.candidates(p.model_copy(update={"borough": "BROOKLYN"}))
    assert "anchor" not in p.model_dump()
    assert str(p.anchor[0]) not in geo.method(p)
    # A nearby polygon cannot replace a missing containing polygon for a ZIP proxy.
    del shapes["10000"], shapes["10001"]
    assert not geo.candidates(p)
    assert geo.nta_names(p) == ["10002"]
    assert "nearby NTAs only" in geo.method(p)


def test_missing_or_modified_layer_returns_no_context(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(geo, "ROOT", tmp_path)
    assert not geo.codes()
    folder = tmp_path / "20260101T000000Z"
    folder.mkdir()
    raw = json.dumps(
        {"version": 1, "edition": folder.name, "id": "35j5-n34v", "index_sha256": "wrong"}
    ).encode()
    (folder / "manifest.json").write_bytes(raw)
    (folder / "index.json").write_text("invalid")
    (tmp_path / "accepted.json").write_text(
        json.dumps({"edition": folder.name, "manifest_sha256": hashlib.sha256(raw).hexdigest()})
    )
    assert not geo.district_candidates(109)
    assert not geo.district_ntas(109)


def test_duplicate_zcta_rejected(tmp_path: Path) -> None:
    roster = [{"zcta5": "10000", "arealand": "37500", "areawater": "0"}] * 221
    row = dict(
        roster[0],
        intptlon="-73.98",
        intptlat="40.75",
        the_geom={
            "type": "MultiPolygon",
            "coordinates": [[list(box(-73.981, 40.749, -73.979, 40.751).exterior.coords)]],
        },
    )
    projected = Transformer.from_crs(4326, 2263, always_xy=True)
    land = box(*projected.transform_bounds(-74, 40.7, -73.9, 40.8))
    (tmp_path / "roster.json").write_text(json.dumps(roster))
    (tmp_path / "areas.json").write_text(json.dumps([row] * 221))
    with pytest.raises(ValueError, match="duplicate ZCTA"):
        ingest.polygons(tmp_path, {"MANHATTAN": land})


@local
def test_independent_raw_layer_checks() -> None:
    # Do not call the build's geometry parsers or use its index as the oracle. Check
    # OTI in original WGS84 and read the DCP archive directly with pyshp.
    folder = geo.ROOT / json.loads((geo.ROOT / "accepted.json").read_bytes())["edition"]
    records = json.loads((folder / "areas.json").read_bytes())
    zctas = STRtree([from_geojson(json.dumps(r["the_geom"])) for r in records])
    with shapefile.Reader(str(RAW / "nynta2020_25d.zip"), encoding="cp1252") as src:
        ntas = [
            (r.record.NTAName, r.record.BoroName.upper(), shape(r.shape.__geo_interface__))
            for r in src.iterShapeRecords()
            if r.record.NTAType == "0"
        ]
    projection = Transformer.from_crs(4326, 2263, always_xy=True)
    areas = [
        p
        for name in [
            "Columbia University",
            "NYU Tandon",
            "Yankee Stadium",
            "Queens College",
            "Fordham University",
            "Broadway & West 116th Street",
            "Staten Island Zoo",
            "Grand Central Terminal",
            "Empire State Building",
            "St. George Ferry Terminal",
            "Brooklyn Museum",
            "CUNY Brooklyn College",
            "Madison Square Garden",
            "Yankee Stadium station",
        ]
        for p in search(PlaceSearch(name=name))
        if p.kind in {"intersection", "point"}
    ]
    assert len(areas) == 15 and {p.borough for p in areas} == set(BOROUGHS)
    outside = set()
    for p in areas:
        hits = zctas.query(Point(p.anchor), predicate="covered_by")
        assert len(hits) == 1 and geo.candidates(p)[0] == records[hits[0]]["zcta5"]
        point = Point(projection.transform(*p.anchor))
        # Higher-resolution independent buffer; two points are in special NTAs.
        circle = point.buffer(
            400 / projection.target_crs.axis_info[0].unit_conversion_factor, quad_segs=128
        )
        inside = {name for name, _, g in ntas if g.covers(point)}
        if not inside:
            outside.add(p.name)
            assert "nearby NTAs only" in geo.method(p)
        else:
            assert all(name in geo.method(p) for name in inside)
        overlaps = {
            name: g.intersection(circle).area for name, boro, g in ntas if boro == p.borough
        }
        eligible = inside | {k for k, v in overlaps.items() if v / circle.area >= 0.01}
        ordered = sorted(eligible, key=lambda name: (name not in inside, -overlaps[name]))
        assert geo.nta_names(p) == ordered
    assert outside == {"Yankee Stadium", "Brooklyn Museum of Art"}
    assert len(geo.codes()) == 211
    assert {r["zcta5"] for r in records} - geo.codes() == {
        "07305",
        "10550",
        "10704",
        "10705",
        "10803",
        "11001",
        "11020",
        "11021",
        "11040",
        "11580",
    }
    assert all(geo.district_candidates(code) and geo.district_ntas(code) for code in DISTRICTS)
    assert geo.district_candidates(109) != geo.cdta_candidates("MN09")
    assert geo.tract_candidates("36061020300") == ["10027"]
    assert not geo.tract_candidates("36085990100")
    assert not geo.district_candidates(164)
    assert not geo.boroughs("07305")


@local
def test_full_footprints_not_weather_points() -> None:
    road = search(PlaceSearch(name="Graham Avenue", borough="BROOKLYN"))[0]
    assert geo.candidates(road) == ["11206", "11211", "11222"]
    assert geo.nta_names(road) == ["East Williamsburg", "Greenpoint", "South Williamsburg"]
    assert geo.candidates(road.model_copy(update={"anchor": (0, 0)})) == geo.candidates(road)
    assert geo.candidates(
        search(PlaceSearch(name="Graham Avenue", borough="STATEN ISLAND"))[0]
    ) == ["10314"]
    harlem = search(PlaceSearch(name="Harlem"))[0]
    assert set(geo.nta_names(harlem)) == {"Harlem (North)", "Harlem (South)"}
    sites = search(PlaceSearch(name="Flushing Meadows Corona Park"))
    assert geo.nta_names(sites[0]) and all(
        geo.nta_names(p) == geo.nta_names(sites[0]) for p in sites
    )
    assert "Central Park" not in geo.nta_names(search(PlaceSearch(name="Central Park"))[0])


@local
def test_verified_geosearch_point_and_local_point_share_path() -> None:
    local = search(PlaceSearch(name="NYU Tandon"))[0]
    feature = {
        "type": "Feature",
        "geometry": {"type": "Point", "coordinates": local.anchor},
        "properties": dict(
            source="nycpad",
            layer="venue",
            country_code="US",
            region_a="NY",
            locality="New York",
            accuracy="point",
            match_type="exact",
            confidence=1,
            borough=local.borough,
            name="Example Hall",
        ),
    }
    # Synthetic provider payload; no real network or additional user information.
    verified = geosearch.candidate(feature, "Example Hall", None, geosearch.boundaries())
    assert verified and geo.candidates(verified) == ["11201"]
    assert (
        geo.nta_names(verified)
        == geo.nta_names(local)
        == ["Downtown Brooklyn-DUMBO-Boerum Hill", "Brooklyn Heights"]
    )
