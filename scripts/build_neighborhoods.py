"""Offline, transactional, additive spatial edition. Never invoked by the API."""

import argparse
import json
import time
from pathlib import Path

from sqlalchemy import Connection

from backend.app.db.config import database_url
from backend.app.db.migration_target import project_connection
from backend.app.schemas.geography import DISTRICTS
from backend.app.services import atlas, evidence, queries
from backend.app.services.spatial_version import BOUNDARY, DATASET, METHOD
from etl.fingerprint import ordered_digest
from etl.scale_preflight import GIB, capacity
from scripts.spatial_sources import CACHE, polygons

DDL = """
CREATE SCHEMA cq_spatial;
CREATE TABLE cq_spatial.edition(singleton boolean PRIMARY KEY CHECK(singleton),
 ready boolean NOT NULL,
 dataset text NOT NULL,boundary text NOT NULL,method text NOT NULL,months date[] NOT NULL);
CREATE TABLE cq_spatial.area(kind text NOT NULL,code text NOT NULL,name text NOT NULL,
 borough text NOT NULL,parent text,geom geometry(MultiPolygon,2263) NOT NULL
 CHECK(NOT ST_IsEmpty(geom) AND ST_IsValid(geom)), PRIMARY KEY(kind,code));
CREATE TABLE cq_spatial.assignment(request_id bigint PRIMARY KEY, month date, district smallint,
 has_point boolean NOT NULL, nta text, tract text, geographic_cd text,
 n_nta smallint NOT NULL,n_tract smallint NOT NULL,n_cd smallint NOT NULL);
CREATE INDEX spatial_cohort ON cq_spatial.assignment(district,month,nta);
CREATE FUNCTION cq_spatial.invalidate() RETURNS trigger LANGUAGE plpgsql AS $$
 BEGIN UPDATE cq_spatial.edition SET ready=false WHERE ready; RETURN NULL; END $$;
"""
# Distinct official codes, not subdivision pieces. A seam within one polygon isn't ambiguous.
BATCH = """WITH points AS MATERIALIZED (
 SELECT request_id,date_trunc('month',created_at)::date AS month,d.code district,
 ST_Transform(r.position::geometry,2263) pt FROM public.service_requests r
 LEFT JOIN boards d ON d.borough=r.administrative_area AND d.board=r.community_board
 WHERE request_id BETWEEN %(lo)s AND %(hi)s),
 unique_points AS (SELECT DISTINCT pt FROM points WHERE pt IS NOT NULL),
 hits AS MATERIALIZED (SELECT p.pt,m.* FROM unique_points p CROSS JOIN LATERAL (
 SELECT count(*) FILTER(WHERE kind='nta') nn,min(code) FILTER(WHERE kind='nta') nta,
 count(*) FILTER(WHERE kind='tract') nt,min(code) FILTER(WHERE kind='tract') tract,
 count(*) FILTER(WHERE kind='district') nd,min(code) FILTER(WHERE kind='district') cd
 FROM (SELECT DISTINCT kind,code FROM pieces WHERE ST_Covers(geom,p.pt)) matched) m)
 INSERT INTO cq_spatial.assignment SELECT p.request_id,p.month,p.district,p.pt IS NOT NULL,
 CASE WHEN nn=1 THEN nta END,CASE WHEN nt=1 THEN tract END,CASE WHEN nd=1 THEN cd END,
 coalesce(nn,0),coalesce(nt,0),coalesce(nd,0) FROM points p LEFT JOIN hits h ON h.pt=p.pt"""


def memory() -> dict[str, int]:
    return {
        k: int(v.split()[0]) * 1024
        for k, v in (s.split(":", 1) for s in Path("/proc/meminfo").read_text().splitlines())
        if k in ("MemAvailable", "SwapFree")
    }


def run(refresh: bool) -> None:
    import resource  # Linux/WSL-only offline capacity profile; not a reader dependency.

    if database_url().port != 15439:
        raise ValueError("Wrong local port")
    start = time.monotonic()
    with project_connection() as c, c.begin():
        initial = capacity()
        baseline = initial["wsl_bytes"]["swap_free"]
        stats = {
            "min_available_bytes": initial["wsl_bytes"]["memory_available"],
            "peak_wal_bytes": 0,
        }
        if not initial["initial_capacity_check"]:
            raise RuntimeError("Capacity gate failed")
        sql = c.exec_driver_sql
        sql(
            "SET LOCAL statement_timeout='180s'; SET LOCAL lock_timeout='5s'; "
            "SET LOCAL temp_file_limit='1GB'; SET LOCAL work_mem='32MB'; "
            "SET LOCAL max_parallel_workers_per_gather=0"
        )
        lsn = sql("SELECT pg_current_wal_insert_lsn()").scalar_one()

        def guard(full: bool = False) -> None:
            mem = memory()
            stats["min_available_bytes"] = min(stats["min_available_bytes"], mem["MemAvailable"])
            wal = int(
                sql("SELECT pg_wal_lsn_diff(pg_current_wal_insert_lsn(),%s)", (lsn,)).scalar_one()
            )
            stats["peak_wal_bytes"] = max(stats["peak_wal_bytes"], wal)
            if (
                mem["SwapFree"] < baseline
                or mem["MemAvailable"] < 4 * GIB
                or wal > 6 * GIB
                or (full and not capacity()["initial_capacity_check"])
            ):
                raise RuntimeError("Resource guard stopped the spatial build")

        # Publish the exact edition and its invalidation triggers together; exclude ETL.
        sql("LOCK TABLE public.service_requests,public.categories IN SHARE MODE")
        receipt = evidence.receipt("scale-ingestion-v1")
        coverage = atlas.verified_coverage(
            c, dict(sql(queries.DATASET_SQL).mappings().one()), receipt
        )
        if (
            coverage.get("version") != DATASET
            or ordered_digest(c, "public.service_requests") != DATASET
        ):
            raise RuntimeError("Accepted edition mismatch")
        if refresh:
            sql(
                "LOCK TABLE cq_spatial.assignment,cq_spatial.area,cq_spatial.edition "
                "IN SHARE ROW EXCLUSIVE MODE"
            )
            if tuple(sql("SELECT dataset,boundary,method FROM cq_spatial.edition").one()) != (
                DATASET,
                BOUNDARY,
                METHOD,
            ):
                raise RuntimeError("Unknown derived schema")
            sql(
                "DELETE FROM cq_spatial.assignment; DELETE FROM cq_spatial.area; "
                "DELETE FROM cq_spatial.edition"
            )
        else:
            sql(DDL)
            for table in (
                "public.service_requests",
                "public.categories",
                "cq_spatial.area",
                "cq_spatial.assignment",
            ):
                sql(
                    "CREATE TRIGGER cq_spatial_dirty AFTER INSERT OR UPDATE OR DELETE OR TRUNCATE "
                    f"ON {table} FOR EACH STATEMENT EXECUTE FUNCTION cq_spatial.invalidate()"
                )
        sql(
            "INSERT INTO cq_spatial.edition VALUES(true,false,%s,%s,%s,%s::date[])",
            (DATASET, BOUNDARY, METHOD, coverage["complete_months"]),
        )
        for row in polygons():
            sql(
                "INSERT INTO cq_spatial.area VALUES (%(kind)s,%(code)s,%(name)s,%(borough)s,"
                "%(parent)s,ST_Multi(ST_SetSRID(ST_GeomFromGeoJSON(%(shape)s),2263)))",
                row,
            )
        sql(
            "CREATE TEMP TABLE pieces ON COMMIT DROP AS SELECT kind, code,"
            "ST_Subdivide(geom,128) geom FROM cq_spatial.area; "
            "CREATE INDEX ON pieces USING gist(geom); ANALYZE pieces"
        )
        sql(
            "CREATE TEMP TABLE boards(code int,borough text,board text, "
            "PRIMARY KEY(borough,board)) ON COMMIT DROP"
        )
        sql("INSERT INTO boards VALUES (%s,%s,%s)", [(d, *pair) for d, pair in DISTRICTS.items()])
        sql("ANALYZE boards")
        end = sql("SELECT max(request_id) FROM public.service_requests").scalar_one()
        matched_at = time.monotonic()
        for lo in range(1, end + 1, 25000):
            guard(full=(lo - 1) % 500000 == 0)
            sql(BATCH, {"lo": lo, "hi": lo + 24999})
            if (lo - 1) % 250000 == 0:
                print("Matched batch through", lo + 24999, flush=True)
        stats["matching_seconds"] = round(time.monotonic() - matched_at, 2)
        sql("ANALYZE cq_spatial.assignment; ANALYZE cq_spatial.area")
        stats.update(reconcile(c))
        if (
            stats["accepted"] != receipt["accepted_facts"]
            or stats["accepted"] != stats["reconciled"]
        ):
            raise RuntimeError("Assignment reconciliation failed")
        if stats["storage_bytes"] > GIB:
            raise RuntimeError("Derived storage allowance exceeded")
        sql("UPDATE cq_spatial.edition SET ready=true")
        guard(full=True)
        stats.update(
            total_seconds=round(time.monotonic() - start, 2),
            driver_peak_rss_kib=resource.getrusage(resource.RUSAGE_SELF).ru_maxrss,
        )
    (CACHE / "build.json").write_text(json.dumps(stats, indent=2) + "\n")
    print(stats)


def reconcile(c: Connection) -> dict:
    return dict(
        c.exec_driver_sql("""SELECT count(*) accepted,count(r.request_id) reconciled,
      count(*) FILTER(WHERE has_point) valid_points,count(*) FILTER(WHERE NOT has_point) missing,
      count(nta) nta_unique,count(*) FILTER(WHERE n_nta>1) nta_multiple,
      count(*) FILTER(WHERE has_point AND n_nta=0) nta_outside,
      count(tract) tract_unique,count(*) FILTER(WHERE n_tract>1) tract_multiple,
      count(*) FILTER(WHERE has_point AND n_tract=0) tract_outside,
      count(DISTINCT nta) matched_ntas,count(DISTINCT tract) matched_tracts,
      count(*) FILTER(WHERE r.administrative_area IN
        ('BRONX','MANHATTAN','BROOKLYN','QUEENS','STATEN ISLAND')
        AND t.borough<>r.administrative_area) borough_disagreements,
      count(*) FILTER(WHERE t.borough IS NOT NULL AND r.administrative_area IN
        ('BRONX','MANHATTAN','BROOKLYN','QUEENS','STATEN ISLAND')) borough_comparable,
      count(*) FILTER(WHERE district<>geographic_cd::int) district_disagreements,
      count(*) FILTER(WHERE district IS NOT NULL AND geographic_cd IS NOT NULL) district_comparable,
      (SELECT sum(pg_total_relation_size(oid))::bigint FROM pg_class
        WHERE relnamespace='cq_spatial'::regnamespace AND relkind='r') storage_bytes,
      (SELECT sum(pg_indexes_size(oid))::bigint FROM pg_class
        WHERE relnamespace='cq_spatial'::regnamespace AND relkind='r') index_bytes
      FROM cq_spatial.assignment a LEFT JOIN public.service_requests r USING(request_id)
      LEFT JOIN cq_spatial.area t ON t.kind='tract' AND t.code=a.tract""")
        .mappings()
        .one()
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--refresh", action="store_true")
    run(parser.parse_args().refresh)
