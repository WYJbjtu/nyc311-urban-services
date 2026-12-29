"""Explicit static-schedule maintenance. Called under the shared research maintenance lock."""

import argparse
import json
import os
import shutil
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, date, datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import httpx

from backend.app.db.edition import sha256
from backend.app.services import transit_store as store
from scripts.transit_ingest import ingest
from scripts.transit_sources import FEEDS, URLS, acquire, publish
from scripts.transit_verify import audit, require

NY = ZoneInfo("America/New_York")


def read(path: Path) -> dict:
    return json.loads(path.read_bytes())


def check() -> dict:
    """Peek at validators without fetching full archives. Some sources reject HEAD."""
    current = store.ROOT / "accepted.json"
    old = store.accepted()[1]["acquisition"] if current.exists() else {}

    def probe(name: str) -> tuple[str, str]:
        try:
            with httpx.stream("GET", URLS[name], timeout=20, follow_redirects=True) as response:
                response.raise_for_status()
                if name not in old:
                    return name, "not acquired"
                for header, field in (("etag", "etag"), ("last-modified", "last_modified")):
                    value = response.headers.get(header)
                    if value and old[name].get(field):
                        return name, "unchanged" if value == old[name][field] else "changed"
                return name, "no comparable HTTP validator"
        except httpx.HTTPError as exc:
            return name, f"unavailable ({type(exc).__name__})"

    with ThreadPoolExecutor(max_workers=4) as pool:
        return {"checked": datetime.now(UTC).isoformat(), "sources": dict(pool.map(probe, URLS))}


def representative(daily: dict, today: date) -> str:
    # Prefer a covered midweek day with a normal (non-holiday) subway timetable.
    common = set.intersection(*(set(days) for days in daily.values()))
    require(today.isoformat() in common, "new schedule does not cover today for every feed")
    options = [date.fromisoformat(day) for day in common]
    peak = max(daily["subway"].values())
    normal = [d for d in options if d.weekday() < 5 and daily["subway"][d.isoformat()] == peak]
    require(bool(normal), "no common regular weekday")
    return min(
        normal, key=lambda d: (d.weekday() not in {1, 2, 3}, d < today, abs(d - today))
    ).isoformat()


def feed_status(feed: str, checks: dict, source: dict) -> dict:
    days = checks["daily_trips"][feed]
    version, start, end = checks["versions"].get(feed, (None, None, None))
    counts = checks["counts"][feed]
    notes = {
        "subway": "Regular schedule; most temporary changes excluded.",
        "supplement": "Alternative subway edition; planned changes primarily cover ~7 days.",
        "mnr": "East of Hudson. No feed_version; archive fingerprint shown.",
        "ferry": "Includes Rockaway bus shuttles. Static developer feed, not live service.",
    }
    note = notes.get(feed, "")
    if (
        start
        and end
        and (date.fromisoformat(start).isoformat(), date.fromisoformat(end).isoformat())
        != (min(days), max(days))
    ):
        note += f" Calendar extent differs from declared {start}–{end}."
    return dict(
        feed=feed,
        name=FEEDS[feed][0],
        version=version or source["sha256"][:12],
        acquired=source["acquired"],
        start=min(days),
        end=max(days),
        available=True,
        note=note.strip(),
        **counts,
    )


def artifacts(root: Path) -> dict:
    files = [root / name for name in ("gtfs.duckdb", "validation.json", "route-scan", "geo.sqlite")]
    for key in ("walk", "raw", "routing"):
        folder = root / key
        require(folder.resolve() == folder and folder.is_dir(), f"missing {key}")
        files.extend(p for p in folder.rglob("*") if p.is_file())
    result = {}
    for path in files:
        require(path.resolve() == path and path.is_file(), "missing or linked artifact")
        result[str(path.relative_to(root))] = dict(sha256=sha256(path), bytes=path.stat().st_size)
    return result


def verify(ref: dict) -> dict:
    root, data = store.resolve(ref)
    require(artifacts(root) == data["artifacts"], "invalid edition files")
    require(audit(root) == read(root / "validation.json"), "failed schedule reproduction")
    return data["status"]


def switch(candidate: dict) -> None:
    pointer = store.ROOT / "accepted.json"
    previous = read(pointer)["current"] if pointer.exists() else None
    if candidate != previous:
        publish(pointer, {"current": candidate, "previous": previous})


def stage() -> Path:
    pointer = store.ROOT / "accepted.json"
    pending = store.ROOT / "pending.json"
    current = read(pointer) if pointer.exists() else {}
    now = datetime.now(UTC)
    if pending.exists():
        root = store.directory(read(pending)["edition"])
        # Never modify an edition already published, even after a crash at pointer switch.
        if (
            not (root / "manifest.json").exists()
            and (
                now - datetime.strptime(root.name, "%Y%m%dT%H%M%SZ").replace(tzinfo=UTC)
            ).total_seconds()
            < 86400
        ):
            require(
                root.name not in {(v or {}).get("edition") for v in current.values()},
                "cannot stage into an accepted edition",
            )
            require(
                root.is_dir() and not any(p.is_symlink() for p in root.rglob("*")),
                "invalid transit staging path",
            )
            return root
    root = store.directory(now.strftime("%Y%m%dT%H%M%SZ"))
    root.mkdir(mode=0o700)
    publish(pending, {"edition": root.name})
    return root


def prepare(root: Path) -> tuple[dict, dict]:
    require(shutil.disk_usage(root).free >= 6 * 1024**3, "insufficient stage capacity")
    sources = acquire(root)
    require(
        set(sources) == set(URLS) and not any("error" in r for r in sources.values()),
        "source unavailable; previous network retained",
    )
    marker = root / "ingested.json"
    previous = read(marker) if marker.exists() else {}
    db = root / "gtfs.duckdb"
    if not (
        previous.get("sources") == sources and db.exists() and previous["sha256"] == sha256(db)
    ):
        ingest(root)
        publish(marker, {"sources": sources, "sha256": sha256(db)})
    checks = audit(root)
    publish(root / "validation.json", checks)
    return sources, checks


def refresh() -> dict:
    root = stage()
    print("Staging", root.name, flush=True)
    sources, checks = prepare(root)
    default_date = representative(checks["daily_trips"], datetime.now(NY).date())
    feeds = [feed_status(feed, checks, sources[f"{feed}.zip"]) for feed in FEEDS]
    if (store.ROOT / "accepted.json").exists():
        current = {f["feed"]: f for f in store.status()["feeds"]}
        for row in feeds:
            old = current[row["feed"]]
            for metric in ("stops", "routes"):
                require(
                    row[metric] >= old[metric] * 0.8, f"{row['feed']} {metric} regression; review"
                )
    from scripts.transit_build import build

    graph = build(root)
    require(graph["calls"] == sum(row["stop_times"] for row in feeds), "graph completeness")
    inventory = artifacts(root)
    require(
        all(
            inventory[f"raw/{name}"]["sha256"] == source["sha256"]
            for name, source in sources.items()
        ),
        "source changed during build",
    )
    graph.update(
        raw_bytes=sum(r["bytes"] for r in sources.values()),
        storage_bytes=sum(r["bytes"] for r in inventory.values()),
        **checks["references"],
    )
    result = dict(edition=root.name, feeds=feeds, graph=graph, default_date=default_date)
    receipt = root / "manifest.json"
    publish(
        receipt,
        dict(
            status=result,
            acquisition=sources,
            artifacts=inventory,
            validated_at=datetime.now(UTC).isoformat(),
        ),
    )
    candidate = {"edition": root.name, "sha256": sha256(receipt)}
    verify(candidate)
    switch(candidate)
    (store.ROOT / "pending.json").unlink(missing_ok=True)
    return result


def run(operation: str) -> dict:
    require(store.ROOT.resolve() == store.ROOT, "linked transit root")
    store.ROOT.mkdir(exist_ok=True, mode=0o700)
    if operation == "check":
        return check()
    if operation == "refresh":
        return refresh()
    pointer = read(store.ROOT / "accepted.json")
    if operation == "rollback" and pointer.get("previous"):
        result = verify(pointer["previous"])
        switch(pointer["previous"])
        return result
    if operation == "rollback":
        print("No predecessor; retained verified network.")
    return verify(pointer["current"])


if __name__ == "__main__":
    os.umask(0o077)
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("check", "verify", "refresh", "rollback"))
    print(json.dumps(run(parser.parse_args().action), indent=2))
