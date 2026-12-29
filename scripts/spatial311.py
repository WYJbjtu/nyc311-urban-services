"""Build DCP assignments in the staged research database; no server access or activation."""

import hashlib
import time
from pathlib import Path

import duckdb
import numpy as np
import shapely as shp
from pyproj import Transformer

from backend.app.schemas.geography import DISTRICTS
from backend.app.services.spatial_version import BOUNDARY, METHOD, SPECIAL
from scripts.acs_geography import ARCHIVES, EQUIV_SHA, RAW, crosswalk, require, shapes

BATCH = 65536
LAYERS = {
    "nta": ("NTA2020", "NTAName", 262),
    "tract": ("GEOID", "CTLabel", 2325),
    "district": ("BoroCD", "BoroCD", 71),
    "cdta": ("CDTA2020", "CDTAName", 71),
}


class Layer:
    """One full native polygon/multipolygon per code, no artificial seams."""

    def __init__(self, codes: list[str], polygons: list[shp.Geometry]) -> None:
        require(len(codes) == len(set(codes)) == len(polygons), "Expected distinct DCP codes")
        self.codes = np.array(codes, dtype=object)
        self.polygons = np.array(polygons, dtype=object)
        shp.prepare(self.polygons)
        self.tree = shp.STRtree(self.polygons)

    def match(self, points: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
        # Tree filters envelopes only. Includes edges; no winner for multiple codes.
        p, g = self.tree.query(points)
        mask = shp.covers(self.polygons[g], points[p])
        p, g = p[mask], g[mask]
        counts = np.bincount(p, minlength=len(points)).astype(np.int16)
        result = np.full(len(points), None, dtype=object)
        result[p] = self.codes[g]
        result[counts != 1] = None
        return result, counts


def register(conn: duckdb.DuckDBPyConnection) -> dict[str, Layer]:
    pins = {Path(path).name + "_25d.zip": sha for path, sha in ARCHIVES.values()}
    pins["equiv.csv"] = EQUIV_SHA
    for filename, expected in pins.items():
        require(
            hashlib.sha256((RAW / filename).read_bytes()).hexdigest() == expected,
            "Unexpected DCP source digest",
        )
    eq = crosswalk()
    layers = {}
    inverse = Transformer.from_crs(2263, 4326, always_xy=True)
    conn.execute("""CREATE TABLE cq_spatial.area(kind VARCHAR, code VARCHAR, name VARCHAR,
        borough VARCHAR, parent_nta VARCHAR, parent_cdta VARCHAR, outline VARCHAR,
        anchor DOUBLE[], PRIMARY KEY(kind,code))""")
    rows = []
    for kind, (key, name, expected) in LAYERS.items():
        codes, polygons = [], []
        for rec, geom in shapes(kind):
            code = str(rec[key])
            if kind == "tract":
                require(eq.get(code) == (rec["NTA2020"], rec["CDTA2020"]), "Tract crosswalk")
            if kind == "nta":
                require((code in SPECIAL) == (rec["NTAType"] != "0"), "Special-area register")
            codes.append(code)
            polygons.append(geom)
            outline = anchor = None
            if kind == "tract" or (kind == "nta" and code not in SPECIAL):
                # Render-only; never use generalized outlines for matching or intersections.
                display = shp.transform(geom.simplify(15), inverse.transform, interleaved=False)
                display = shp.set_precision(display, 0.000001)
                require(
                    display.geom_type in ("Polygon", "MultiPolygon") and not display.is_empty,
                    "Unexpected rendered boundary",
                )
                outline = shp.to_geojson(display)
                anchor = list(inverse.transform(*geom.representative_point().coords[0]))
            rows.append(
                (
                    kind,
                    code,
                    str(rec[name]),
                    rec.get("BoroName", "").upper(),
                    rec.get("NTA2020"),
                    rec.get("CDTA2020"),
                    outline,
                    anchor,
                )
            )
        require(len(codes) == expected, "Incomplete geographic register")
        layers[kind] = Layer(codes, polygons)
    conn.executemany("INSERT INTO cq_spatial.area VALUES(?,?,?,?,?,?,?,?)", rows)
    districts, tracts = layers["district"], layers["tract"]
    hits = tracts.tree.query(districts.polygons, predicate="intersects")
    conn.execute("CREATE TABLE cq_spatial.context(district INTEGER, tract VARCHAR)")
    conn.executemany(
        "INSERT INTO cq_spatial.context VALUES (?,?)",
        [(int(districts.codes[i]), tracts.codes[j]) for i, j in zip(*hits, strict=True)],
    )
    return layers


def match_positions(conn: duckdb.DuckDBPyConnection, layers: dict[str, Layer]) -> int:
    sql = conn.execute
    sql("""CREATE TEMP TABLE distinct_positions AS SELECT row_number() OVER () AS i, lon, lat
         FROM (SELECT DISTINCT lon, lat FROM service_requests
         WHERE lon IS NOT NULL AND lat IS NOT NULL)""")
    sql("""CREATE TEMP TABLE point_matches(lon DOUBLE, lat DOUBLE, nta VARCHAR, n_nta SMALLINT,
        tract VARCHAR, n_tract SMALLINT, geographic_cd VARCHAR, n_cd SMALLINT,
        cdta VARCHAR, n_cdta SMALLINT)""")
    forward = Transformer.from_crs(4326, 2263, always_xy=True)
    n = sql("SELECT count(*) FROM distinct_positions").fetchone()[0]
    for start in range(0, n, BATCH):
        data = sql(
            "SELECT lon,lat FROM distinct_positions WHERE i>? AND i<=?", (start, start + BATCH)
        ).fetchnumpy()
        x, y = forward.transform(data["lon"], data["lat"])
        points = shp.points(x, y)
        for kind, layer in layers.items():
            col = "geographic_cd" if kind == "district" else kind
            number = "n_cd" if kind == "district" else "n_" + kind
            winners, data[number] = layer.match(points)
            # Avoid object type inference on mostly/all-null batches. Empty code is
            # not in the verified register and becomes SQL NULL before the join.
            data[col] = np.where(data[number] == 1, winners, "").astype(str)
        conn.register("batch_hits", data)
        try:
            sql("""INSERT INTO point_matches SELECT lon, lat,
                nullif(nta::VARCHAR,''), n_nta, nullif(tract::VARCHAR,''), n_tract,
                nullif(geographic_cd::VARCHAR,''), n_cd, nullif(cdta::VARCHAR,''), n_cdta
                FROM batch_hits""")
        finally:
            conn.unregister("batch_hits")
    require(sql("SELECT count(*) FROM point_matches").fetchone()[0] == n, "Position count")
    sql("DROP TABLE distinct_positions")
    return n


def verify_crosswalk(conn: duckdb.DuckDBPyConnection) -> dict:
    """Independently resolve all direct-NTA versus tract-crosswalk discrepancies."""
    rows = conn.execute("""SELECT r.lon, r.lat, a.tract, a.nta, t.parent_nta, count(*)
        FROM cq_spatial.assignment a JOIN service_requests r USING(request_id)
        JOIN cq_spatial.area t ON t.kind='tract' AND t.code=a.tract
        WHERE a.nta<>t.parent_nta GROUP BY 1,2,3,4,5""")
    forward = Transformer.from_crs(4326, 2263, always_xy=True)
    eq = crosswalk()
    ntas = {r["NTA2020"]: g for r, g in shapes("nta")}
    tracts = {r["GEOID"]: g for r, g in shapes("tract")}
    checked = 0
    near = True
    while batch := rows.fetchmany(256):
        for lon, lat, tract, nta, parent, count in batch:
            point = shp.Point(*forward.transform(lon, lat))
            require(
                eq[tract][0] == parent
                and tracts[tract].covers(point)
                and ntas[nta].covers(point)
                and not ntas[parent].covers(point),
                "Unexplained tract/NTA discrepancy",
            )
            near &= ntas[parent].distance(point) <= 1.0
            checked += count
    return {"crosswalk_checked": checked, "all_within_one_foot": near if checked else None}


def audit(conn: duckdb.DuckDBPyConnection, layers: dict[str, Layer]) -> dict:
    # Separate full join, independent of the coordinate join that built the assignments.
    summary = conn.execute("""SELECT count(*) AS joined,
        count(r.request_id) AS requests, count(a.request_id) AS assignments,
        count(DISTINCT a.request_id) AS unique_ids,
        count(*) FILTER (WHERE has_point) AS valid_points,
        count(*) FILTER (WHERE NOT has_point) AS missing,
        countif(has_point<>(r.lon IS NOT NULL) OR has_point<>(r.lat IS NOT NULL)) AS point_errors,
        count(nta) AS nta_unique, count(tract) AS tract_unique,
        count(geographic_cd) AS cd_unique, count(cdta) AS cdta_unique,
        countif(n_nta>1) AS nta_multiple, countif(n_tract>1) AS tract_multiple,
        countif(n_cd>1) AS cd_multiple, countif(n_cdta>1) AS cdta_multiple,
        count(district) AS reported_district,
        countif(district IS NOT NULL AND geographic_cd IS NOT NULL) AS district_comparable,
        countif(district<>geographic_cd::INTEGER) AS district_disagreements,
        countif(nta<>t.parent_nta) AS tract_nta_disagreements,
        countif(cdta<>t.parent_cdta) AS tract_cdta_disagreements
        FROM service_requests r FULL JOIN cq_spatial.assignment a USING(request_id)
        LEFT JOIN cq_spatial.area t ON t.kind='tract' AND t.code=a.tract""")
    stats = dict(zip([c[0] for c in summary.description], summary.fetchone(), strict=True))
    require(
        stats["joined"] == stats["requests"] == stats["assignments"] == stats["unique_ids"] > 0,
        "One assignment per request required",
    )
    require(stats["point_errors"] == 0, "Lost or incomplete point")
    # Independently reproject and test an ID-stable sample without a tree or deduplication.
    sample = conn.execute("""SELECT lon,lat,nta,n_nta,tract,n_tract,geographic_cd,n_cd,cdta,n_cdta
        FROM service_requests JOIN cq_spatial.assignment USING(request_id)
        WHERE has_point ORDER BY hash(request_id),request_id LIMIT 256""").fetchall()
    transform = Transformer.from_crs(4326, 2263, always_xy=True)
    for lon, lat, *values in sample:
        point = shp.Point(*transform.transform(lon, lat))
        for j, kind in enumerate(("nta", "tract", "district", "cdta")):
            layer = layers[kind]
            codes = layer.codes[shp.covered_by(point, layer.polygons)]
            require(
                values[2 * j : 2 * j + 2] == [codes[0] if len(codes) == 1 else None, len(codes)],
                "Direct spatial check failed",
            )
    if stats["tract_nta_disagreements"]:
        stats.update(verify_crosswalk(conn))
        require(stats["crosswalk_checked"] == stats["tract_nta_disagreements"], "Conflict count")
    return {**stats, "direct_layer_checks": len(sample) * len(layers)}


def build(conn: duckdb.DuckDBPyConnection) -> dict:
    """Called only on a fresh staged database. The caller verifies/seals the entire file."""
    started = time.monotonic()
    sql = conn.execute
    sql("CREATE SCHEMA cq_spatial")
    layers = register(conn)
    positions = match_positions(conn, layers)
    sql("CREATE TEMP TABLE reported_boards(district SMALLINT, borough VARCHAR, board VARCHAR)")
    conn.executemany(
        "INSERT INTO reported_boards VALUES (?,?,?)",
        [(code, *pair) for code, pair in DISTRICTS.items()],
    )
    sql("""CREATE TABLE cq_spatial.assignment AS
        SELECT r.request_id, date_trunc('month',r.created_at)::DATE AS month, b.district,
        p.lon IS NOT NULL AS has_point, p.nta, p.tract, p.geographic_cd, p.cdta,
        coalesce(p.n_nta,0) AS n_nta, coalesce(p.n_tract,0) AS n_tract,
        coalesce(p.n_cd,0) AS n_cd, coalesce(p.n_cdta,0) AS n_cdta
        FROM service_requests r LEFT JOIN reported_boards b
        ON r.administrative_area=b.borough AND r.community_board=b.board
        LEFT JOIN point_matches p ON p.lon=r.lon AND p.lat=r.lat
        ORDER BY b.district, month, p.nta""")
    sql("DROP TABLE point_matches; DROP TABLE reported_boards")
    stats = audit(conn, layers)
    sql(
        "CREATE TABLE cq_spatial.edition AS SELECT ? AS boundary, ? AS method, ? AS assignments",
        (BOUNDARY, METHOD, stats["assignments"]),
    )
    return {
        **stats,
        "boundary": BOUNDARY,
        "method": METHOD,
        "unique_positions": positions,
        "seconds": round(time.monotonic() - started, 3),
    }
