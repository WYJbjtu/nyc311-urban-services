"""Construct, compare and seal a new independent 311 image. No service writes."""

import json
import os
import time
from calendar import monthrange
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

import duckdb

from backend.app.db.edition import ROOT, sha256
from etl.fetch_nyc311 import atomic, canonical, digest
from scripts.capture311 import NY, capacity, now
from scripts.check311 import compare, controls

type DB = duckdb.DuckDBPyConnection
URL = "https://data.cityofnewyork.us/d/erm2-nwe9"
SOURCE = "nyc-open-data:erm2-nwe9"
# The CSV is the official minimized projection. Calendar dates have no time zone;
# only the three source / extraction / ingestion clocks are absolute instants.
PROJECTION = """
SELECT unique_key AS external_request_id, created_date::TIMESTAMP AS created_at,
 closed_date::TIMESTAMP AS closed_at,
 resolution_action_updated_date::TIMESTAMP AS resolution_action_updated_at,
 coalesce(agency,'Unspecified (agency)') AS agency_code, agency_name AS reported_agency_name,
 coalesce(complaint_type,'Unspecified (category)') AS category_label,descriptor AS category_detail,
 status, borough AS administrative_area, community_board, incident_zip AS postal_code,
 open_data_channel_type AS submission_channel,longitude::DOUBLE AS lon,latitude::DOUBLE AS lat,
 portal_updated_at::TIMESTAMPTZ AS source_row_updated_at, stamp AS source_observed_at,
 ?::TIMESTAMPTZ AS ingested_at,
 (location IS NULL AND longitude IS NULL AND latitude IS NULL) OR
 (lon BETWEEN -180 AND 180 AND lat BETWEEN -90 AND 90 AND (lon<>0 OR lat<>0) AND
 abs(lon-regexp_extract(location,'^POINT *[(]([^ ]+) ([^)]*)[)]$',1)::DOUBLE)<=0.000001 AND
 abs(lat-regexp_extract(location,'^POINT *[(]([^ ]+) ([^)]*)[)]$',2)::DOUBLE)<=0.000001) AS geo_ok
FROM read_csv(?,header=true,all_varchar=true,filename=true,strict_mode=true)
JOIN clocks USING(filename)
"""
ATTRIBUTES = [
    "created_at",
    "closed_at",
    "resolution_action_updated_at",
    "agency_code",
    "reported_agency_name",
    "category_label",
    "category_detail",
    "status",
    "administrative_area",
    "community_board",
    "postal_code",
    "submission_channel",
    "lon",
    "lat",
]


def require(condition: bool, reason: str) -> None:
    if not condition:
        raise ValueError(reason)


def load(path: Path) -> dict:
    return json.loads(path.read_bytes())


def raw(folder: Path, plan: dict) -> tuple[list[dict], dict]:
    manifests = {}
    pages = []
    for member in plan["months"]:
        m = member["month"][:7]
        manifest = folder / f"{m}.json"
        info = load(manifest)
        require(info["source"] == member, "unexpected partition")
        manifests[m] = sha256(manifest)
        cursor = None
        count = 0
        for index, page in enumerate(info["pages"]):
            name = f"{m}-{index:03}.csv"
            require(
                page["file"] == name
                and page["after"] == cursor
                and sha256(folder / name) == page["sha256"],
                "invalid page chain",
            )
            count += page["rows"]
            cursor = page["cursor"]
            pages.append(page)
        require(count == info["spec"]["cap"], "invalid page count")
    return pages, manifests


def stage_month(db: DB, folder: Path, member: dict, pages: list[dict], ingested: str) -> Path:
    m = member["month"][:7]
    target = folder / f"{m}.parquet"
    receipt = folder / f"{m}.stage.json"
    proof = sha256(folder / f"{m}.json")
    if receipt.exists():
        state = load(receipt)
        require(
            proof == state["manifest"] and sha256(target) == state["sha256"], "bad staged month"
        )
        return target
    files = [
        (str(folder / page["file"]), page["observed"])
        for page in pages
        if page["file"].startswith(m)
    ]
    db.execute(
        "CREATE OR REPLACE TEMP TABLE clocks(filename VARCHAR PRIMARY KEY,stamp TIMESTAMPTZ)"
    )
    if files:
        db.executemany("INSERT INTO clocks VALUES (?,?)", files)
        db.execute(
            "CREATE OR REPLACE TEMP TABLE incoming AS " + PROJECTION,
            [ingested, [f[0] for f in files]],
        )
        n, valid = db.execute("""SELECT count(*),countif(geo_ok AND created_at IS NOT NULL AND
            external_request_id::BIGINT>0 AND source_row_updated_at<=source_observed_at)
            FROM incoming""").fetchone()
        require(
            n == valid == load(folder / f"{m}.json")["spec"]["cap"],
            "invalid fields, clocks or positions",
        )
        db.execute("CREATE OR REPLACE TEMP TABLE batch AS SELECT * EXCLUDE(geo_ok) FROM incoming")
        db.execute("DROP TABLE incoming")
    manifest = load(folder / f"{m}.json")
    if "base" in manifest:
        from backend.app.db.edition import directory

        parent = directory(manifest["base"]["release"]) / target.name
        require(sha256(parent) == manifest["base"]["sha256"], "delta base changed")
        if files:
            db.execute(
                """INSERT INTO batch SELECT b.* FROM read_parquet(?) b ANTI JOIN batch
            USING (external_request_id)""",
                [str(parent)],
            )
        else:
            db.execute(
                "CREATE OR REPLACE TEMP TABLE batch AS SELECT * FROM read_parquet(?)", [str(parent)]
            )
    row = db.execute("""SELECT count(*),count(DISTINCT external_request_id),min(created_at),
     max(created_at),max(source_row_updated_at) FROM batch""").fetchone()
    expected = [datetime.fromisoformat(member[x]) for x in ("first", "last", "revised")]
    require(
        row[0] == row[1] == int(member["n"]) and list(row[2:]) == expected,
        f"{m}: partition mismatch; inspect removals and reacquire affected partition",
    )
    tmp = target.with_suffix(".part")
    db.execute(
        "COPY (SELECT * FROM batch ORDER BY created_at,external_request_id) TO ? (FORMAT parquet)",
        [str(tmp)],
    )
    tmp.replace(target)
    db.execute("DROP TABLE batch")
    atomic(receipt, canonical(dict(manifest=proof, sha256=sha256(target))))
    print(now(), "staged", m, row[0], flush=True)
    return target


def materialize(db: DB, paths: list[Path]) -> None:
    from backend.app.ai.catalog import REVIEWED_AGENCIES, REVIEWED_CATEGORIES

    db.read_parquet([str(p) for p in paths]).create_view("staged")
    db.execute("""CREATE TABLE categories AS SELECT row_number() OVER (ORDER BY category_label)::INT
     AS category_id,category_label FROM (SELECT DISTINCT category_label FROM staged);
     CREATE TABLE agencies AS SELECT DISTINCT 1 AS source_id,agency_code,
     NULL::VARCHAR AS display_name
     FROM staged;""")
    require(
        set(codes(db, "categories", "category_label")) <= REVIEWED_CATEGORIES
        and set(codes(db, "agencies", "agency_code")) <= REVIEWED_AGENCIES,
        "New public label requires review before external use",
    )
    db.execute("""CREATE TABLE service_requests AS SELECT external_request_id::BIGINT AS request_id,
     1 AS source_id, s.* EXCLUDE(category_label), c.category_id FROM staged s
     JOIN categories c USING(category_label) ORDER BY created_at,request_id""")
    db.execute("DROP VIEW staged")
    db.execute("""CREATE UNIQUE INDEX request_identity ON service_requests(request_id);
    CREATE SCHEMA public;
    CREATE VIEW public.service_requests AS SELECT * FROM main.service_requests;
    CREATE VIEW public.agencies AS SELECT * FROM main.agencies;
    CREATE VIEW public.categories AS SELECT * FROM main.categories;
    ANALYZE""")
    db.execute(
        "CREATE TABLE data_sources AS SELECT ? AS source_key, ? AS dataset_url", [SOURCE, URL]
    )


def codes(db: DB, table: str, col: str) -> list[str]:
    return [r[0] for r in db.execute(f"SELECT {col} FROM {table} ORDER BY 1").fetchall()]


def reconcile(db: DB, previous: Path | None = None) -> dict:
    legacy = ROOT / "legacy"
    if previous is None:
        original = load(legacy / "accepted.json")
        require(original["version"] == "9767c5876521e37918c8ccc4ec73224f", "wrong reference")
        for name, sha in original["files"].items():
            require(sha256(legacy / name) == sha, "legacy archive mismatch")
        files = [str(legacy / name) for name in original["files"] if name.startswith("2025-")]
        db.execute(
            """CREATE OR REPLACE TEMP TABLE baseline AS SELECT * REPLACE(
         created_at::timestamp AS created_at, closed_at::timestamp AS closed_at,
         resolution_action_updated_at::timestamp AS resolution_action_updated_at,
         lon::double AS lon,lat::double AS lat,
         source_row_updated_at::timestamptz AS source_row_updated_at)
         FROM read_csv(?,header=true,all_varchar=true)""",
            [files],
        )
        cutoff = "2025-11-01"
    else:
        db.read_parquet([str(p) for p in sorted(previous.glob("20??-??.parquet"))]).create_view(
            "prior"
        )
        db.execute("CREATE OR REPLACE TEMP TABLE baseline AS SELECT * FROM prior")
        cutoff = load(previous / "accepted.json")["max_created_at"]
    diff = {k: f"b.{k} IS DISTINCT FROM a.{k}" for k in ATTRIBUTES}
    changes = ", ".join(f"countif({expr}) AS {k}" for k, expr in diff.items())
    # Only compare clocks separately. An upstream republish need not change a retained value.
    cursor = db.execute(f"""SELECT count(*) AS matched,
        countif({" OR ".join(diff.values())}) AS changed,
        countif(a.source_row_updated_at IS DISTINCT FROM b.source_row_updated_at) AS restamped,
        {changes} FROM baseline b JOIN (SELECT * FROM service_requests JOIN categories
        USING(category_id)) a USING(external_request_id)""")
    stats = dict(zip([c[0] for c in cursor.description], cursor.fetchone(), strict=True))
    prior, distinct = db.execute(
        "SELECT count(*),count(distinct external_request_id) FROM baseline"
    ).fetchone()
    require(
        prior == distinct and (previous is not None or prior == 3_018_653), "reference cardinality"
    )
    stats.update(
        prior=prior,
        missing_from_scope=prior - stats["matched"],
        unchanged=stats["matched"] - stats["changed"],
        added_before_cutoff=db.execute(
            """SELECT count(*) FROM service_requests ANTI JOIN baseline
        USING(external_request_id) WHERE created_at<?""",
            [cutoff],
        ).fetchone()[0],
        cutoff=cutoff,
    )
    db.execute("DROP TABLE baseline")
    return stats


def calendar(db: DB, plan: dict) -> dict:
    rows = db.execute(
        """SELECT (created_at::DATE),count(*) FROM service_requests GROUP BY 1 ORDER BY 1"""
    ).fetchall()
    days = {r[0] for r in rows}
    first, last = rows[0][0], rows[-1][0]
    start = date.fromisoformat(plan["start"][:10])
    require(first >= start and last < date.fromisoformat(plan["end"][:10]), "outside scope")
    missing = [
        (start + timedelta(days=i)).isoformat()
        for i in range((last - start).days + 1)
        if start + timedelta(days=i) not in days
    ]
    # A late-night release may already include the early hours of the next reporting day.
    # Never certify its trailing day based on a non-zero count alone.
    released = datetime.fromtimestamp(plan["release"], NY).date()
    complete = []
    partial = []
    for item in plan["months"]:
        a = date.fromisoformat(item["month"][:10])
        b = a.replace(day=monthrange(a.year, a.month)[1])
        whole = b < min(last, released) and not any(
            d.startswith(a.isoformat()[:7]) for d in missing
        )
        (complete if whole else partial).append(a.isoformat())
    require(bool(complete) and not missing, "unexplained empty days or no complete month")
    d = date.fromisoformat(complete[-1])
    return dict(
        first=first.isoformat(),
        last=last.isoformat(),
        missing=missing,
        complete_months=complete,
        partial_months=partial,
        last_complete_month_end=d.replace(day=monthrange(d.year, d.month)[1]).isoformat(),
        complete_through=(min(last, released) - timedelta(days=1)).isoformat(),
        days=len(days),
    )


def audit(db: DB, meta: dict) -> None:
    n, ids, join, first, last = (
        db.execute("""SELECT count(*),count(DISTINCT request_id),count(a.agency_code),
    min(created_at),max(created_at) FROM service_requests r JOIN categories c USING(category_id)
    LEFT JOIN agencies a USING(source_id,agency_code)""").fetchone()
    )
    require(
        n == ids == join == meta["count"]
        and first.isoformat() == meta["min_created_at"]
        and last.isoformat() == meta["max_created_at"],
        "fact and dimension cardinality mismatch",
    )
    require(
        db.execute("SELECT count(*) FROM cq_spatial.assignment").fetchone()[0] == n,
        "assignment cardinality",
    )
    require(
        db.execute("SELECT edition,population FROM research_edition").fetchall()
        == [(meta["edition"], n)],
        "identity mismatch",
    )


def build(folder: Path, previous: Path | None = None) -> dict:
    from scripts.spatial311 import build as spatial

    started = time.monotonic()
    seal = folder / "accepted.json"
    require(not seal.exists(), "cannot overwrite accepted version")
    plan = load(folder / "scope.json")
    marker = load(folder / "captured.json")
    require(
        marker["plan"] == sha256(folder / "scope.json")
        and marker["total"] == plan["capacity"]["approved_population"]
        and plan["dictionary"] == sha256(ROOT / "dictionary.xlsx"),
        "incomplete capture",
    )
    capacity(marker["total"])
    independent = controls(folder)
    pages, manifests = raw(folder, plan)
    edition = digest(
        canonical(dict(release=folder.name, plan=marker["plan"], manifests=manifests))
    )[:32]
    image = folder / "research.duckdb"
    # Only disposable, unsealed build files can be replaced. Raw and normalized batches survive.
    stage = folder / "staging.duckdb"
    for file in [stage, folder / "staging.duckdb.wal"]:
        file.unlink(missing_ok=True)
    ingested = now()
    with duckdb.connect(
        str(stage),
        config={
            "threads": 4,
            "memory_limit": "4GB",
            "temp_directory": str(folder / "spill"),
            "max_temp_directory_size": "8GB",
        },
    ) as db:
        db.execute("SET timezone='UTC'; SET preserve_insertion_order=false")
        paths = [stage_month(db, folder, m, pages, ingested) for m in plan["months"]]
        materialize(db, paths)
        print(now(), "checking controls", flush=True)
        checks = compare(db, independent)
        base = reconcile(db)
        print(now(), "reconciled", base, flush=True)
        delta = reconcile(db, previous) if previous else None
        n, a, b, obs, ing = db.execute("""SELECT count(*),min(created_at),max(created_at),
            max(source_observed_at),max(ingested_at) FROM service_requests""").fetchone()
        require(n == marker["total"], "scope mismatch")
        db.execute(
            "CREATE TABLE research_edition AS SELECT ? AS edition,? AS population", [edition, n]
        )
        meta = dict(
            source_key=SOURCE,
            dataset_url=URL,
            release=folder.name,
            edition=edition,
            count=n,
            min_created_at=a.isoformat(),
            max_created_at=b.isoformat(),
            latest_observed_at=obs.isoformat(),
            latest_ingested_at=ing.isoformat(),
            published=datetime.fromtimestamp(plan["release"], UTC).isoformat(),
            acquired=marker["checked"],
            manifests=manifests,
            raw_bytes=sum(p["bytes"] for p in pages),
            pages=len(pages),
            controls=checks,
            baseline=base,
            predecessor=delta,
            plan=marker["plan"],
            categories=codes(db, "categories", "category_label"),
            agencies=codes(db, "agencies", "agency_code"),
            **calendar(db, plan),
        )
        print(now(), "assigning geography", flush=True)
        meta["spatial"] = spatial(db)
        audit(db, meta)
        db.execute("CHECKPOINT")
    os.chmod(stage, 0o400)
    stage.replace(image)
    meta.update(
        sha256=sha256(image),
        bytes=image.stat().st_size,
        accepted_at=now(),
        build_seconds=round(time.monotonic() - started, 3),
    )
    atomic(seal, canonical(meta))
    return meta
