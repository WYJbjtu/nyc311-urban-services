"""Synthetic spatial cases, no project-specific source files or PostgreSQL required."""

from datetime import timedelta
from pathlib import Path

import duckdb
import pytest
import shapely as shp
from fastapi import HTTPException
from pyproj import Transformer

from backend.app.db import edition, research
from backend.app.schemas.neighborhood import AreaDetail, AreaWindow, Boundaries, TractContext
from backend.app.services import coverage as coverage_service
from backend.app.services import neighborhood
from scripts import spatial311


def test_covers_requires_one_distinct_code() -> None:
    a, b = shp.box(0, 0, 1, 1), shp.box(1, 0, 2, 1)
    layer = spatial311.Layer(["A", "B"], [a, b])
    winners, counts = layer.match(shp.points([0, 1, 2, 3], [0, 0, 0, 0]))
    assert winners.tolist() == ["A", None, "B", None]
    assert counts.tolist() == [1, 2, 1, 0]
    with pytest.raises(ValueError, match="distinct DCP codes"):
        spatial311.Layer(["A", "A"], [a, b])


def register(conn: duckdb.DuckDBPyConnection) -> dict[str, spatial311.Layer]:
    x, y = Transformer.from_crs(4326, 2263, always_xy=True).transform(-74, 40.7)
    poly = shp.box(x - 50, y - 50, x + 50, y + 50)
    outline = shp.to_geojson(shp.box(1, 1, 2, 2))
    conn.execute("""CREATE TABLE cq_spatial.area(kind VARCHAR, code VARCHAR, name VARCHAR,
        parent_nta VARCHAR, parent_cdta VARCHAR, outline VARCHAR, anchor DOUBLE[])""")
    conn.execute(
        """INSERT INTO cq_spatial.area VALUES
        ('nta', 'BK0101','A', NULL,NULL,?,[1,1]), ('nta','BK0261','Special',NULL,NULL,?,[1,1]),
        ('tract','123','T','BK0101','BK01',?,[1,1])""",
        [outline] * 3,
    )
    conn.execute("CREATE TABLE cq_spatial.context AS SELECT 301 AS district, '123' AS tract")
    return {
        k: spatial311.Layer([code], [poly])
        for k, code in {"district": "302", "nta": "BK0101", "cdta": "BK01", "tract": "123"}.items()
    }


def test_crosswalk_direct_check(monkeypatch: pytest.MonkeyPatch) -> None:
    x, y = Transformer.from_crs(4326, 2263, always_xy=True).transform(-74, 40.7)
    polygon = shp.box(x - 50, y - 50, x + 50, y + 50)
    shapes = {
        "nta": [
            ({"NTA2020": "A"}, polygon),
            ({"NTA2020": "B"}, shp.box(x + 0.1, y - 1, x + 10, y + 1)),
        ],
        "tract": [({"GEOID": "T"}, polygon)],
    }
    monkeypatch.setattr(spatial311, "shapes", shapes.__getitem__)
    monkeypatch.setattr(spatial311, "crosswalk", lambda: {"T": ("B", "X")})
    with duckdb.connect(":memory:") as c:
        c.execute("""CREATE SCHEMA cq_spatial;
            CREATE TABLE service_requests AS SELECT 1 AS request_id, -74 AS lon, 40.7 AS lat;
            CREATE TABLE cq_spatial.assignment AS SELECT 1 AS request_id,'T' AS tract,'A' AS nta;
            CREATE TABLE cq_spatial.area AS SELECT 'tract' AS kind,'T' AS code,'B' AS parent_nta""")
        assert spatial311.verify_crosswalk(c) == {
            "crosswalk_checked": 1,
            "all_within_one_foot": True,
        }
        shapes["nta"][1] = ({"NTA2020": "B"}, polygon)
        with pytest.raises(ValueError, match="Unexplained tract/NTA discrepancy"):
            spatial311.verify_crosswalk(c)


def test_unmatched_batch_preserves_null_codes() -> None:
    with duckdb.connect(":memory:") as c:
        c.execute("CREATE SCHEMA cq_spatial")
        layers = register(c)
        c.execute("CREATE TABLE service_requests AS SELECT -75::DOUBLE AS lon, 40::DOUBLE AS lat")
        assert spatial311.match_positions(c, layers) == 1
        assert c.execute(
            "SELECT nta,n_nta,tract,geographic_cd,cdta FROM point_matches"
        ).fetchone() == (None, 0, None, None, None)


def test_research_readout_and_privacy(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(spatial311, "register", register)
    monkeypatch.setenv("CITYQUERY_RESEARCH", "1")
    path = tmp_path / "synthetic.duckdb"
    with duckdb.connect(str(path)) as c:
        c.execute("""CREATE TABLE service_requests AS SELECT i AS request_id,
            TIMESTAMP '2026-01-01' + CASE WHEN i>200 THEN interval '1 day'
                ELSE interval '0 seconds' END AS created_at,
            TIMESTAMP '2026-01-01 01:30:00' AS closed_at,
            CASE WHEN i<=100 THEN 'Closed' ELSE 'Open' END AS status,
            1 AS category_id, 'BROOKLYN' AS administrative_area,
            CASE WHEN i=202 THEN NULL ELSE '01 BROOKLYN' END AS community_board,
            CASE WHEN i=201 THEN NULL ELSE -74::DOUBLE END AS lon,
            CASE WHEN i=201 THEN NULL ELSE 40.7::DOUBLE END AS lat FROM range(1,203) t(i);
            CREATE SCHEMA public;
            CREATE VIEW public.service_requests AS SELECT * FROM main.service_requests;
            CREATE TABLE categories AS SELECT 1 AS category_id, 'Test' AS category_label;
            CREATE TABLE research_edition AS SELECT 'synthetic' AS edition, 202 AS population""")
        stats = spatial311.build(c)
        assert stats["unique_positions"] == 1 and stats["assignments"] == 202
        assert stats["missing"] == 1 and stats["reported_district"] == 201
        assert stats["district_comparable"] == stats["district_disagreements"] == 200
        assert stats["tract_unique"] == stats["nta_unique"] == stats["cdta_unique"] == 201
    meta = dict(
        edition="synthetic",
        count=202,
        bytes=path.stat().st_size,
        sha256=edition.sha256(path),
        first="2026-01-01",
        last="2026-01-02",
        complete_through="2026-01-02",
        source_key="synthetic",
        dataset_url="https://example.com",
        complete_months=[],
        partial_months=["2026-01-01"],
        min_created_at="2026-01-01",
        max_created_at="2026-01-02",
        latest_observed_at="2026-01-03",
        latest_ingested_at="2026-01-04",
    )
    monkeypatch.setattr(edition, "accepted", lambda: (path, meta))
    monkeypatch.setattr(coverage_service, "accepted", lambda: (path, meta))
    pool = research.pool()
    q = AreaWindow(borough="BROOKLYN", district=301, start="2026-01-01", end="2026-01-02")
    try:
        with research.snapshot(pool) as db:
            boundaries = Boundaries(**neighborhood.boundaries(db))
            assert [r.code for r in boundaries.items] == ["BK0101"]
            assert len(TractContext(**neighborhood.context(db, q)).items) == 1
            shown, coverage = neighborhood.partition(db, q)
            assert shown == {"BK0101": 200} and coverage["district_total"] == 200
            card = AreaDetail(**neighborhood.detail(db, q, "BK0101"))
            assert card.count == 200 and card.median_hours == 1.5
            assert card.closed_percent_band == 50 and card.leading_problem == "Test"
            # The extra day includes one unmatched report. Complementary suppression
            # must also remove the previously published area on a direct URL.
            longer = AreaWindow(
                borough="BROOKLYN", district=301, start="2026-01-01", end="2026-01-03"
            )
            assert neighborhood.areas(db, longer)["items"] == []
            with pytest.raises(HTTPException, match="area_not_disclosed"):
                neighborhood.detail(db, longer, "BK0101")
            year_plus = q.model_copy(update={"end": q.start + timedelta(days=367)})
            with pytest.raises(HTTPException, match="neighborhood_review_window_exceeded"):
                neighborhood.areas(db, year_plus)
            meta["count"] = 203
            with pytest.raises(HTTPException, match="spatial_edition_unavailable"):
                neighborhood.edition(db)
    finally:
        pool.dispose()
