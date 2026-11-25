"""Compare normalized and flat snapshots in transaction-local PostgreSQL tables."""

import argparse
import json
import platform
import statistics
import time
from collections.abc import Callable, Iterable
from dataclasses import replace
from datetime import datetime
from pathlib import Path
from typing import Any

from sqlalchemy import Connection

from backend.app.db.migration_target import project_connection
from benchmarks.collect_storage import relation_sizes
from benchmarks.parity import bounded_rows, reference, verify
from benchmarks.query_contracts import QueryContract, contracts_by_name
from benchmarks.run_benchmark import database_fingerprint, run_once
from benchmarks.scale_input import Freeze
from benchmarks.summary import spread
from etl.fetch_nyc311 import MAX_ROWS
from etl.fingerprint import ordered_digest

NORMALIZED = ["data_sources", "agencies", "categories", "service_requests"]
FLAT = "service_requests_flat"
CATEGORY_JOIN = "LEFT JOIN categories AS c ON c.category_id = r.category_id"
AGENCY_JOIN = (
    "LEFT JOIN agencies AS a\n"
    "                ON (a.source_id, a.agency_code) = (r.source_id, r.agency_code)"
)
CANDIDATE = Path(__file__).with_name("candidate_indexes.sql").read_text(encoding="utf-8")


def flat_query(contract: QueryContract) -> QueryContract:
    """Keep projection, filters, ordering and parameters identical across layouts."""
    sql = (
        contract.sql.replace("FROM service_requests AS r", f"FROM {FLAT} AS r")
        .replace(CATEGORY_JOIN, "")
        .replace(AGENCY_JOIN, "")
        .replace("c.category_label", "r.category_label")
        .replace("a.display_name", "r.agency_display_name")
    )
    return replace(contract, sql=sql)


def workload(
    start: str,
    end: str,
    agency: str,
    radius: tuple[float, float, float] | None,
) -> tuple[QueryContract, ...]:
    contracts = contracts_by_name()
    cases = [
        replace(query, parameters={**query.parameters, "start": start, "end": end})
        for query in contracts.values()
        if query.name != "q5_radius_search"
    ]
    search = cases[0]
    first, last = datetime.fromisoformat(start), datetime.fromisoformat(end)
    if first.tzinfo is not None or last.tzinfo is not None or first >= last:
        raise ValueError("Use increasing source-local timestamps without UTC offsets")
    middle = first + (last - first) / 2
    cases.insert(
        1,
        replace(
            search, name="q1_agency_search", parameters={**search.parameters, "agency_code": agency}
        ),
    )
    cases.insert(
        2,
        replace(
            cases[1],
            name="q1_agency_search_narrow",
            parameters={**cases[1].parameters, "end": middle.isoformat()},
        ),
    )
    if radius is not None:
        lon, lat, metres = radius
        if not (-180 <= lon <= 180 and -90 <= lat <= 90 and 0 < metres <= 5000):
            raise ValueError("Radius requires valid longitude, latitude and metres in (0, 5000]")
        query = contracts["q5_radius_search"]
        cases.append(
            replace(
                query,
                parameters={
                    **query.parameters,
                    "longitude": lon,
                    "latitude": lat,
                    "radius_metres": metres,
                    "start": start,
                    "end": end,
                },
            )
        )
    return tuple(cases)


def cohort(
    conn: Connection, start: str, end: str, rows: int, selection: str = "external_request_id"
) -> dict[str, Any]:
    orders = {
        "external_request_id": "r.external_request_id",
        "cityquery-hash-v1": (
            """md5('cityquery-v1:' || r.external_request_id) COLLATE "C", """
            "r.external_request_id"
        ),
    }
    if selection not in orders:
        raise ValueError("unknown cohort selection")
    conn.exec_driver_sql(
        f"""
        CREATE TEMP TABLE cohort ON COMMIT DROP AS
        SELECT r.*
        FROM public.service_requests AS r
        JOIN public.data_sources AS s USING (source_id)
        WHERE s.source_key = 'nyc-open-data:erm2-nwe9'
          AND r.created_at >= %(start)s AND r.created_at < %(end)s
        ORDER BY {orders[selection]}
        LIMIT %(rows)s
        """,
        {"start": start, "end": end, "rows": rows},
    )
    stats = (
        conn.exec_driver_sql(
            """
        SELECT count(*) AS rows, count(position) AS points,
               count(DISTINCT agency_code) AS agency_codes,
               count(DISTINCT category_id) AS categories,
               count(*) FILTER (WHERE agency_code IS NULL) AS missing_agency,
               count(*) FILTER (WHERE category_id IS NULL) AS missing_category,
               count(*) FILTER (WHERE administrative_area IS NULL) AS missing_area,
               count(DISTINCT administrative_area) AS area_labels,
               min(created_at) AS first_created, max(created_at) AS last_created,
               array_agg(DISTINCT mapping_version) AS mapping_versions
        FROM pg_temp.cohort
        """
        )
        .mappings()
        .one()
    )
    if stats["rows"] != rows:
        raise ValueError(f"Requested {rows} accepted records but found only {stats['rows']}")
    return {**stats, "snapshot_digest": ordered_digest(conn, "pg_temp.cohort")}


def time_sql(conn: Connection, statements: Iterable[str]) -> float:
    started = time.perf_counter()
    for sql in statements:
        conn.exec_driver_sql(sql)
    return (time.perf_counter() - started) * 1000


def create_layouts(conn: Connection, *, indexed_load: bool = False) -> dict[str, float]:
    for name in NORMALIZED:
        conn.exec_driver_sql(
            f"CREATE TEMP TABLE {name} (LIKE public.{name} INCLUDING ALL) ON COMMIT DROP"
        )
    conn.exec_driver_sql("""
        ALTER TABLE pg_temp.agencies
        ADD FOREIGN KEY (source_id) REFERENCES pg_temp.data_sources
        """)
    conn.exec_driver_sql("""
        ALTER TABLE pg_temp.service_requests
        ADD FOREIGN KEY (source_id) REFERENCES pg_temp.data_sources,
        ADD FOREIGN KEY (source_id, agency_code) REFERENCES pg_temp.agencies,
        ADD FOREIGN KEY (category_id) REFERENCES pg_temp.categories
        """)
    conn.exec_driver_sql(f"""
        CREATE TEMP TABLE {FLAT}
        (LIKE public.service_requests INCLUDING ALL) ON COMMIT DROP
        """)
    conn.exec_driver_sql(f"""
        ALTER TABLE pg_temp.{FLAT}
        DROP COLUMN source_id, DROP COLUMN category_id,
        ADD COLUMN source_key text COLLATE "C" NOT NULL CHECK (source_key ~ '[^[:space:]]'),
        ADD COLUMN dataset_url text NOT NULL CHECK (dataset_url ~ '[^[:space:]]'),
        ADD COLUMN category_label text COLLATE "C" CHECK (category_label ~ '[^[:space:]]'),
        ADD COLUMN agency_display_name text CHECK (agency_display_name ~ '[^[:space:]]'),
        ADD UNIQUE (source_key, external_request_id)
        """)
    if indexed_load:
        install_candidate(conn)  # Empty tables: measure index maintenance during INSERT.
    normalized = time_sql(
        conn,
        [
            "INSERT INTO pg_temp.data_sources OVERRIDING SYSTEM VALUE "
            "SELECT s.* FROM public.data_sources s "
            "WHERE EXISTS (SELECT 1 FROM pg_temp.cohort r WHERE r.source_id = s.source_id)",
            "INSERT INTO pg_temp.agencies SELECT a.* FROM public.agencies a "
            "WHERE EXISTS (SELECT 1 FROM pg_temp.cohort r "
            "WHERE (r.source_id, r.agency_code) = (a.source_id, a.agency_code))",
            "INSERT INTO pg_temp.categories OVERRIDING SYSTEM VALUE "
            "SELECT c.* FROM public.categories c "
            "WHERE EXISTS (SELECT 1 FROM pg_temp.cohort r WHERE r.category_id = c.category_id)",
            "INSERT INTO pg_temp.service_requests OVERRIDING SYSTEM VALUE "
            "SELECT * FROM pg_temp.cohort ORDER BY external_request_id",
        ],
    )
    cols = (
        conn.exec_driver_sql("""
        SELECT attname FROM pg_attribute
        WHERE attrelid = 'pg_temp.cohort'::regclass AND attnum > 0 AND NOT attisdropped
          AND attname NOT IN ('source_id', 'category_id')
        ORDER BY attnum
        """)
        .scalars()
        .all()
    )
    quote = conn.dialect.identifier_preparer.quote
    columns = ", ".join(map(quote, cols))
    projection = ", ".join(f"r.{quote(col)}" for col in cols)
    flat = time_sql(
        conn,
        [
            f"""INSERT INTO pg_temp.{FLAT}
            ({columns}, source_key, dataset_url, category_label, agency_display_name)
            OVERRIDING SYSTEM VALUE
            SELECT {projection}, s.source_key, s.dataset_url, c.category_label, a.display_name
            FROM pg_temp.cohort r
            JOIN public.data_sources s ON s.source_id = r.source_id
            LEFT JOIN public.categories c ON c.category_id = r.category_id
            LEFT JOIN public.agencies a
                ON (a.source_id, a.agency_code) = (r.source_id, r.agency_code)
            ORDER BY r.external_request_id"""
        ],
    )
    return {"normalized": normalized, "flat": flat}


def install_candidate(conn: Connection) -> dict[str, float]:
    flat = CANDIDATE.replace("agency_created_candidate", "agency_created_flat").replace(
        "ON pg_temp.service_requests", f"ON pg_temp.{FLAT}"
    )
    return {"normalized": time_sql(conn, [CANDIDATE]), "flat": time_sql(conn, [flat])}


def replay_write_cost(conn: Connection, rows: int, reverse: bool = False) -> dict[str, Any]:
    batch = min(rows, 1000)
    timings = {}
    for name, relation, key in (
        ("normalized", "service_requests", "source_id"),
        ("flat", FLAT, "source_key"),
    )[:: -1 if reverse else 1]:
        savepoint = conn.begin_nested()
        try:
            timings[name] = time_sql(
                conn,
                [
                    f"""INSERT INTO pg_temp.{relation} OVERRIDING SYSTEM VALUE
                    SELECT * FROM pg_temp.{relation} ORDER BY external_request_id LIMIT {batch}
                    ON CONFLICT ({key}, external_request_id) DO UPDATE
                    SET ingested_at = EXCLUDED.ingested_at + INTERVAL '1 second'"""
                ],
            )
        finally:
            savepoint.rollback()
    return {"batch_rows": batch, "elapsed_ms": timings}


def write_trials(
    conn: Connection, rows: int, reps: int, guard: Callable[[], None] | None = None
) -> dict:
    timings = {v: {k: [] for k in ("normalized", "flat")} for v in ("baseline", "candidate")}
    load_times = {v: {k: [] for k in layouts} for v, layouts in timings.items()}
    for i in range(reps):
        for variant in tuple(timings)[:: -1 if i % 2 else 1]:
            sp = conn.begin_nested()
            try:
                load = create_layouts(conn, indexed_load=(variant == "candidate"))
                if guard:
                    guard()
                for layout, ms in load.items():
                    load_times[variant][layout].append(ms)
                for table in [*NORMALIZED, FLAT]:
                    conn.exec_driver_sql(f"ANALYZE pg_temp.{table}")
                result = replay_write_cost(conn, rows, reverse=bool(i % 2))
                for k, v in result["elapsed_ms"].items():
                    timings[variant][k].append(v)
            finally:
                sp.rollback()
    return {
        v: dict(
            batch_rows=min(1000, rows),
            repetitions=reps,
            client_ms={k: spread(x) for k, x in layouts.items()},
            layout_insert_ms={k: spread(x) for k, x in load_times[v].items()},
            layout_insert_rows=rows,
        )
        for v, layouts in timings.items()
    }


def measure(
    conn: Connection,
    cases: tuple[QueryContract, ...],
    repetitions: int,
    rows: int,
    guard: Callable[[], None] | None = None,
) -> dict[str, Any]:
    for name in [*NORMALIZED, FLAT]:
        conn.exec_driver_sql(f"ANALYZE pg_temp.{name}")
    storage = {
        "normalized": relation_sizes(conn, NORMALIZED, temporary=True),
        "flat": relation_sizes(conn, [FLAT], temporary=True),
    }
    for size in storage.values():
        size["bytes_per_request"] = size["total_bytes"] / rows
    results = {}
    for query in cases:
        if guard:
            guard()
        layouts = {"normalized": query, "flat": flat_query(query)}
        expected, actual = [
            bounded_rows(conn, case.sql, case.parameters) for case in layouts.values()
        ]
        if expected != actual:
            raise RuntimeError(f"Normalized and flat results differ for {query.name}")
        independent, matched = reference(conn, query)
        verify(expected, independent)
        if query.name.startswith(("q1", "q5")) and len(expected) == query.parameters["limit"]:
            anchor = expected[-1]
            extra = (
                {"last_time": anchor[5]}  # q1 created_at
                if query.name.startswith("q1")
                else {"last_distance": anchor[-1]}  # q5 distance_metres
            )
            page = replace(query, parameters={**query.parameters, **extra, "last_id": anchor[0]})
            next_expected, _ = reference(conn, page)
            for layout_page in (page, flat_query(page)):
                verify(bounded_rows(conn, layout_page.sql, layout_page.parameters), next_expected)
        runs: dict[str, list[dict[str, Any]]] = {"normalized": [], "flat": []}
        for i in range(repetitions):
            for name in tuple(layouts)[:: -1 if i % 2 else 1]:
                runs[name].append(run_once(conn, layouts[name]))
        results[query.name] = {
            "parameters": query.parameters,
            "matching_result_rows": len(expected),
            "matched_facts": matched,
            "layouts": {
                name: {
                    "runs": values,
                    "execution_ms_median": statistics.median(v["execution_ms"] for v in values),
                    "execution_ms_min": min(v["execution_ms"] for v in values),
                    "execution_ms_max": max(v["execution_ms"] for v in values),
                }
                for name, values in runs.items()
            },
        }
    return {"storage": storage, "queries": results}


def compare(
    conn: Connection,
    tiers: list[int],
    start: str,
    end: str,
    agency: str,
    repetitions: int,
    radius: tuple[float, float, float] | None = None,
    broad_agency: str | None = None,
    selection: str = "external_request_id",
    *,
    frozen: Freeze | None = None,
    guard: Callable[[], None] | None = None,
) -> dict[str, Any]:
    if frozen is not None:
        frozen.tier(tiers, start, end, selection)
        if guard is None or repetitions != 5:
            raise ValueError("missing scale trial limits")
    elif repetitions < 1 or not tiers or not all(1 <= n <= MAX_ROWS for n in tiers):
        raise ValueError("Pass positive repetitions and at least one bounded tier of 1–5,000 rows")
    cases = workload(start, end, agency, radius)
    if broad_agency is not None:
        cases += (
            replace(
                cases[0],
                name="q1_broad_agency",
                parameters={**cases[0].parameters, "agency_code": broad_agency},
            ),
        )
    env = database_fingerprint(conn)
    settings = dict(
        conn.exec_driver_sql("""
        SELECT name, setting FROM pg_settings
        WHERE name IN ('work_mem', 'shared_buffers', 'random_page_cost',
                       'max_parallel_workers_per_gather', 'effective_cache_size', 'jit')
        """).all()
    )
    results = {}
    for rows in sorted(set(tiers)):
        # Roll back each tier to discard all temporary relations before the next tier.
        savepoint = conn.begin_nested()
        try:
            manifest = cohort(conn, start, end, rows, selection)
            agency_count = conn.exec_driver_sql(
                "SELECT count(*) FROM pg_temp.cohort WHERE agency_code = %(agency)s",
                {"agency": agency},
            ).scalar_one()
            if agency_count in (0, rows):
                raise ValueError(f"Agency must match a proper subset at tier {rows}")
            enabled = tuple(q for q in cases if q.name != "q5_radius_search" or manifest["points"])
            read_layouts = conn.begin_nested()
            try:
                load_ms = create_layouts(conn)
                baseline = measure(conn, enabled, repetitions, rows, guard)
                build_ms = install_candidate(conn)
                candidate = measure(conn, enabled, repetitions, rows, guard)
            finally:
                read_layouts.rollback()
            # Fresh equivalent temp relations for each trial: savepoint rollback alone
            # cannot undo physical bloat from a prior variant's upsert.
            writes = write_trials(conn, rows, 1 if frozen else repetitions, guard)
            candidate["upsert_probe"] = writes["candidate"]
            baseline["upsert_probe"] = writes["baseline"]
            results[rows] = {
                "cohort": {**manifest, "agency_matches": agency_count},
                "layout_load_ms": load_ms,
                "index_build_ms": build_ms,
                "baseline": baseline,
                "candidate": candidate,
                "radius_status": (
                    "measured"
                    if radius and manifest["points"]
                    else "unavailable: no retained points"
                    if radius
                    else "disabled"
                ),
            }
        finally:
            savepoint.rollback()
    return {
        "database": env,
        "client_platform": platform.platform(),
        "planner_settings": settings,
        "selection": {"start": start, "end": end, "order": selection},
        "cache": "matched result check before timing; warmed; layouts alternate",
        "candidate_ddl": CANDIDATE,
        "tiers": results,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--start", required=True)
    parser.add_argument("--end", required=True)
    parser.add_argument("--agency", required=True)
    parser.add_argument("--tier", type=int, action="append", required=True)
    parser.add_argument("--repetitions", type=int, default=5)
    parser.add_argument("--radius", type=float, nargs=3, metavar=("LON", "LAT", "METRES"))
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    with project_connection() as conn:
        conn.exec_driver_sql("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ")
        result = compare(
            conn, args.tier, args.start, args.end, args.agency, args.repetitions, args.radius
        )
    args.output.parent.mkdir(parents=True, exist_ok=True)
    # CLI artifacts must never include exact spatial parameters or plan predicates.
    from benchmarks.summary import compact

    args.output.write_text(
        json.dumps(compact(result), indent=2, default=str) + "\n", encoding="utf-8"
    )


if __name__ == "__main__":
    main()
