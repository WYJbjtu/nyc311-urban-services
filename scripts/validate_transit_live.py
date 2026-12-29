"""Finite, explicit validation of MTA snapshots. Save counts only, never feed bodies."""

import json
import re
import time
from datetime import UTC, date, datetime
from pathlib import Path

import duckdb

from backend.app.db.edition import research, sha256
from backend.app.services import transit_dates, transit_live, transit_live_feeds, transit_store


def _counts(
    key: str,
    snapshot: transit_live_feeds.Snapshot,
    catalog: transit_live.Catalog,
    db: duckdb.DuckDBPyConnection,
    root: Path,
    now: float,
) -> dict:
    source = transit_live_feeds.SOURCES[key]
    payload = snapshot.payload
    if payload is None:
        return {}
    if source.kind == "equipment":
        return {
            "equipment": len(payload),
            "station_matched": sum(
                any(
                    catalog.station("subway", code)
                    for code in re.split(r"[,/\s]+", row["elevatorsgtfsstopid"])
                )
                for row in payload
            ),
        }
    if source.kind == "outages":
        return {
            "rows": len(payload),
            "not_upcoming": sum(row["isupcomingoutage"] == "N" for row in payload),
        }
    if source.kind == "alerts":
        alerts = [e.alert for e in payload.entity if e.HasField("alert")]
        selectors = [item for alert in alerts for item in alert.informed_entity]
        return {
            "alerts": len(alerts),
            "in_effect_by_period": sum(
                transit_live._active(alert, now) is not None for alert in alerts
            ),
            "route_selectors": sum(bool(i.route_id) for i in selectors),
            "matched_routes": sum(
                catalog.line(transit_live.AGENCIES.get(i.agency_id, ""), i.route_id)
                in catalog.labels
                for i in selectors
                if i.route_id
            ),
            "station_selectors": sum(bool(i.stop_id) for i in selectors),
            "matched_stations": sum(
                bool(catalog.station(transit_live.AGENCIES.get(i.agency_id, ""), i.stop_id))
                for i in selectors
                if i.stop_id
            ),
        }
    network = source.network
    updates = [e.trip_update for e in payload.entity if e.HasField("trip_update")]
    calls = [s for u in updates for s in u.stop_time_update]
    # Check exact (published service day, static operator, route ID, trip ID)
    # against raw GTFS rows, not the live resolver. No fuzzy trip matching.
    active = set()
    for day in {u.trip.start_date for u in updates if re.fullmatch(r"\d{8}", u.trip.start_date)}:
        for feed, service in transit_dates.services(root, date.fromisoformat(day)):
            if (
                feed == network
                or (network == "subway" and feed == "supplement")
                or (
                    network == "bus"
                    and feed in {"mtabs", "bronx", "brooklyn", "manhattan", "staten", "queens"}
                )
            ):
                active.add((day, feed, service))
    db.execute("DELETE FROM active")
    if active:
        db.executemany("INSERT INTO active VALUES (?,?,?)", sorted(active))
    exact = set(
        db.execute("""
        SELECT day,route_id,trip_id FROM trips JOIN active USING(feed,service_id)
    """).fetchall()
    )
    return {
        "trip_updates": len(updates),
        "exact_static_trips": sum(
            (u.trip.start_date, u.trip.route_id, u.trip.trip_id) in exact for u in updates
        ),
        "matched_routes": sum(
            catalog.line(network, u.trip.route_id) in catalog.labels for u in updates
        ),
        "stop_updates": len(calls),
        "matched_stations": sum(bool(catalog.station(network, event.stop_id)) for event in calls),
        "explicit_cancellations": sum(
            u.trip.schedule_relationship == u.trip.CANCELED for u in updates
        ),
    }


def validate() -> dict:
    if not research():
        raise ValueError("Use the research worktree")
    root = transit_store.active()
    db_file = root / "gtfs.duckdb"
    if sha256(db_file) != transit_store.artifact_digest(root, db_file.name):
        raise ValueError("Static schedule hash mismatch")
    catalog = transit_live._catalog(root)
    started = time.monotonic()
    snapshots = transit_live_feeds.retrieve(set(transit_live_feeds.SOURCES))
    elapsed = round((time.monotonic() - started) * 1000, 2)
    now = time.time()
    samples = []
    for station in ("subway:117", "subway:702", "lirr:102", "mnr:1", "subway:S31"):
        keys = transit_live._sources(catalog.select(station, None), station)
        if any(time.monotonic() + 1 >= transit_live_feeds.CACHE[key].expires for key in keys):
            continue  # Never initiate a second upstream fetch in this check.
        start = time.monotonic()
        result = transit_live.live(station)
        samples.append(
            {
                "station": station,
                "latency_ms": round((time.monotonic() - start) * 1000, 2),
                "cached": all(f["cached"] for f in result["feeds"]),
                **{
                    key: len(result[key])
                    for key in ("arrivals", "alerts", "cancellations", "outages")
                },
            }
        )
    with duckdb.connect(str(db_file), read_only=True) as db:
        db.execute("CREATE TEMP TABLE active(day VARCHAR, feed VARCHAR, service_id VARCHAR)")
        reports = [
            {
                **transit_live_feeds.report(key, snapshot, cached, now),
                **_counts(key, snapshot, catalog, db, root, now),
            }
            for key, (snapshot, cached) in snapshots.items()
        ]
    return {
        "edition": root.name,
        "checked_at": transit_live_feeds.iso(now),
        "batch_ms": elapsed,
        "feeds": reports,
        "samples": samples,
    }


if __name__ == "__main__":
    report = validate()
    folder = Path(__file__).resolve().parents[1] / ".local/phase3b-live"
    if folder.is_symlink():
        raise ValueError("Use project-local storage")
    folder.mkdir(mode=0o700, exist_ok=True)
    output = folder / f"{datetime.now(UTC):%Y%m%dT%H%M%S.%fZ}.json"
    with output.open("x") as file:
        json.dump(report, file, indent=2)
    print(output)
    for feed in report["feeds"]:
        print(feed["id"], feed["state"], feed["latency_ms"], feed["age_s"])
