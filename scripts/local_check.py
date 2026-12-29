"""Offline, read-only acceptance checks shared by launch and isolated restores."""

import json
import os
import sys

STAGES = (
    "research mode and data paths",
    "311 DuckDB image, schema, spatial edition or control totals",
    "accepted reference catalogue (HPD, ACS, weather, geography and rents)",
    "geographic reference or basemap indexes",
    "schedule, routing assets or executable permissions",
    "historical transit database or source counts",
    "phase2e/311/accepted.json",
    "ai/weather-versions/current.json",
)


def requests() -> dict:
    from backend.app.ai import semantic
    from backend.app.db import edition, research
    from backend.app.services import neighborhood

    _, meta = edition.accepted()
    pool = research.pool()  # Attests the image SHA and size before opening read-only.
    try:
        with research.snapshot(pool) as db:
            semantic.verify(db)
            neighborhood.edition(db)
            assigned = db.exec_driver_sql("SELECT count(*) FROM cq_spatial.assignment").scalar_one()
            years = dict(
                db.exec_driver_sql(
                    "SELECT year(created_at), count(*) FROM public.service_requests GROUP BY 1"
                ).all()
            )
            if not years or sum(years.values()) != assigned or assigned != meta["count"]:
                raise ValueError
            for year, count in years.items():
                if count != meta["controls"][f"area-{year}"]["count"]:
                    raise ValueError
    finally:
        pool.dispose()
    return {key: meta[key] for key in ("edition", "count", "sha256")} | {"by_year": years}


def catalogue() -> dict:
    from backend.app.ai import profiles, weather
    from backend.app.services.research_status import datasets

    rows = datasets()
    expected = set("311 hpd buildings weather acs1 acs5 streeteasy zori hud fmr geography".split())
    if len(rows) != len(expected) or {r["id"] for r in rows} != expected:
        raise ValueError
    if any(not r["available"] or not r["edition"] or r["count"] <= 0 for r in rows):
        raise ValueError
    profiles.fingerprint()
    weather.edition()
    return {r["id"]: {"edition": r["edition"], "count": r["count"]} for r in rows}


def geography() -> None:
    from backend.app.ai import acs_geography, discovery, geosearch, rent_geo, streets
    from backend.app.db.edition import sha256
    from backend.app.services import basemap

    for path, digest in (
        (discovery.DIRECTORY, discovery.REVIEWED),
        (streets.INDEX, streets._INDEX_DIGEST),
        (geosearch.BOUNDARIES, geosearch.SHA256),
        (acs_geography.STORE, acs_geography.CDTAS_SHA256),
    ):
        if path.resolve() != path or sha256(path) != digest:
            raise ValueError
    if not rent_geo.codes() or not (basemap.ROOT / "regional/index.json").is_file():
        raise ValueError
    # Exercise both checked SQLite indexes with a small, public city-centre viewport.
    basemap.viewport(-74.01, 40.71, -74.00, 40.72, 12)


def schedule() -> dict:
    from backend.app.db.edition import sha256, stamp
    from backend.app.services import transit_geo, transit_store

    root, manifest = transit_store.accepted()
    for name, item in manifest["artifacts"].items():
        path = root / name
        if (
            not path.is_relative_to(root)
            or path.resolve() != path
            or stamp(path)[2] != item["bytes"]
        ):
            raise ValueError
        if name != "gtfs.duckdb" and sha256(path) != item["sha256"]:
            raise ValueError
    if not os.access(root / "route-scan", os.X_OK):
        raise ValueError
    status = manifest["status"]
    with transit_geo._schedule(root) as db:
        trips = dict(db.execute("SELECT feed, count(*) FROM trips GROUP BY feed").fetchall())
    if not trips or trips != {r["feed"]: r["trips"] for r in status["feeds"]}:
        raise ValueError
    return {"edition": status["edition"], "feeds": len(trips), "trips": sum(trips.values())}


def history() -> dict:
    from backend.app.services import transit_history
    from scripts.transit_history_sources import SOURCES

    path, status = transit_history._edition()
    with transit_history._reader(path) as db:
        # Table names come only from the source-code allowlist.
        counts = {k: db.execute(f'SELECT count(*) FROM "{k}"').fetchone()[0] for k in SOURCES}
    if counts != {r["id"]: r["rows"] for r in status["sources"]}:
        raise ValueError
    return {"edition": status["edition"], "sources": len(counts), "rows": sum(counts.values())}


def main() -> int:
    stage = STAGES[0]
    try:
        from backend.app.local_paths import DATA

        if os.getenv("CITYQUERY_RESEARCH") != "1" or not DATA.is_dir():
            raise ValueError
        for name in STAGES[6:]:
            stage = name
            path = DATA / name
            if path.resolve() != path or not path.is_file():
                raise ValueError
        stage = STAGES[1]
        report = requests()
        stage = STAGES[2]
        report["datasets"] = catalogue()
        stage = STAGES[3]
        geography()
        stage = STAGES[4]
        report["transit"] = schedule()
        stage = STAGES[5]
        report["history"] = history()
        print(json.dumps(report, sort_keys=True))
        return 0
    except Exception as error:
        # Never echo SQL, user-provided configuration, exception messages or absolute paths.
        print(f"Data check failed for {stage} ({type(error).__name__})", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
