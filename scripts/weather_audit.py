"""Seal both independently checked weather products as one read-only local edition."""

import argparse
import json
import sqlite3
from contextlib import closing
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime
from pathlib import Path

from backend.app.ai import weather
from backend.app.ai.weather_store import (
    BASE,
    EDITION_KEY,
    END,
    LOCAL,
    START,
    VARIABLES,
    research_status,
)
from scripts.weather import BOROUGHS, digest, save


def inspect_sources() -> dict:
    ghcn = BASE / "weather"
    supplement = BASE / "weather-extra"
    receipts = [
        ghcn / "accepted.json",
        supplement / "accepted.json",
        ghcn / "verified.json",
        supplement / "verified.json",
    ]
    base, extra, audit, hourly = [json.loads(path.read_bytes()) for path in receipts]
    if base["period"] != [str(START), str(END)] or (extra["start"], extra["end"]) != (
        str(START),
        str(END),
    ):
        raise ValueError("Weather temporal scope mismatch")
    if hourly["edition"] != weather.edition() or audit["sqlite_sha256"] != base["sqlite_sha256"]:
        raise ValueError("Missing independent weather checks")
    if EDITION_KEY:
        source = BASE / "source.json"
        receipts.append(source)
        checks = json.loads(source.read_bytes())["indicators"]
        for year in range(START.year, END.year + 1):
            if digest(BASE / f"grid-{year}.html") != checks[str(year)]:
                raise ValueError("Grid file inventory mismatch")
    station_inputs = [s["source"] for s in base["stations"].values() if s["eligible"]]
    records = {
        ghcn / "raw" / r["file"]: r
        for r in [*base["metadata"], *station_inputs, *audit["unit_audit"]["receipts"]]
    }
    records.update({supplement / "raw" / name: r for name, r in extra["sources"].items()})
    for file, record in records.items():
        if file.stat().st_size != record["bytes"] or digest(file) != record["sha256"]:
            raise ValueError(f"Changed weather input: {file.name}")
    return dict(
        manifests={str(p.relative_to(BASE)): digest(p) for p in receipts},
        raw_bytes=sum(r["bytes"] for r in records.values()),
        acquired=max(r["retrieved"] for r in [*station_inputs, *extra["sources"].values()]),
        grid_modified=max(
            parsedate_to_datetime(r["last_modified"])
            for name, r in extra["sources"].items()
            if "-cty-" in name and r["last_modified"]
        ).isoformat(),
    )


def compare(db: sqlite3.Connection, table: str, dimension: str) -> dict:
    # Both editions have unique primary keys on (station|borough, date, variable).
    days = db.execute(f"SELECT max(date) FROM legacy.{table}").fetchone()[0]
    old = db.execute(f"SELECT count(*) FROM legacy.{table}").fetchone()[0]
    new = db.execute(f"SELECT count(*) FROM main.{table} WHERE date <= ?", (days,)).fetchone()[0]
    match, changed = db.execute(
        f"SELECT count(*),sum(a.value!=b.value) FROM legacy.{table} a "
        f"JOIN main.{table} b USING ({dimension},date,variable)"
    ).fetchone()
    return dict(
        previous=old,
        through=days,
        matched=match,
        value_changed=changed,
        absent=old - match,
        added=new - match,
    )


def coverage(db: sqlite3.Connection, table: str) -> dict:
    stats = {}
    for metric, count, first, last, days in db.execute(
        "SELECT variable,count(*),min(date),max(date),count(DISTINCT date) "
        f"FROM {table} GROUP BY variable"
    ):
        stats[metric] = dict(count=count, first=first, last=last, days=days)
    return stats


def inventory(paths: list[Path]) -> dict:
    sites = set()
    sources = {}
    revisions = {}
    for name, path in zip(("ghcnd", "hourly"), paths, strict=True):
        with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as db:
            db.execute(
                "ATTACH ? AS legacy",
                ((LOCAL / path.parent.name / path.name).as_uri() + "?mode=ro",),
            )
            if (
                db.execute("PRAGMA integrity_check").fetchall() != [("ok",)]
                or db.execute("PRAGMA foreign_key_check").fetchall()
            ):
                raise ValueError("Weather integrity check failed")
            station_ids = {s for (s,) in db.execute("SELECT id FROM stations")}
            if not station_ids or station_ids.intersection(sites):
                raise ValueError("Missing or duplicate station")
            sites.update(station_ids)
            sources[name] = coverage(db, "observations")
            revisions[name] = compare(db, "observations", "station")
            if name == "hourly":
                sources["grid"] = coverage(db, "area_daily")
                revisions["grid"] = compare(db, "area_daily", "borough")
                scaled = db.execute(
                    "SELECT max(date) FROM area_daily WHERE source LIKE '%-scaled.csv'"
                ).fetchone()[0]
                if (
                    db.execute(
                        "SELECT count(*) FROM area_daily WHERE date<=?", (scaled,)
                    ).fetchone()[0]
                    != ((datetime.fromisoformat(scaled).date() - START).days + 1) * 10
                ):
                    raise ValueError("Incomplete scaled county product")
    cells = [v for variables in sources.values() for v in variables.values()]
    first = min(s["first"] for s in cells)
    last = max(s["last"] for s in cells)
    complete = min(scaled, min(s["last"] for s in cells))
    ghcn_end = max(s["last"] for s in sources["ghcnd"].values())
    grid_end = max(s["last"] for s in sources["grid"].values())
    missing = [
        f"{kind} {var}: {n} days without reports"
        for kind, variables in sources.items()
        for var, data in variables.items()
        if (n := (END - START).days + 1 - data["days"])
    ]
    return dict(
        id="weather",
        edition=weather.edition(),
        first=first,
        last=last,
        complete_through=complete,
        count=sum(v["count"] for v in cells),
        published=None,
        stations=len(sites),
        grid_last=grid_end,
        grid_scaled_through=scaled,
        metrics=list(VARIABLES),
        geographies=[*BOROUGHS, "30 km buffer"],
        missing=missing,
        notes=[
            f"GHCN-Daily through {ghcn_end}; station and variable coverage varies.",
            f"County estimates TAVG/PRCP through {grid_end}, preliminary after {scaled}.",
            "Reported hours averaged on NYC days (≥90%); most recent days provisional. "
            "Cells are not independent samples.",
        ],
        sources=sources,
        versus_phase2d=revisions,
        sqlite_bytes=sum(p.stat().st_size for p in paths),
    )


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("publish", "verify"))
    action = parser.parse_args().action
    checked = inspect_sources() | inventory(weather.stores())
    if action == "publish":
        if not EDITION_KEY or (BASE / "status.json").exists():
            raise ValueError("Not a new staged weather edition")
        save(BASE / "status.json", dict(**checked, validated=datetime.now(UTC).isoformat()))
    elif EDITION_KEY:
        accepted = research_status()
        if any(accepted[k] != v for k, v in checked.items()):
            raise ValueError("Weather edition changed since validation")
    print(
        json.dumps(
            {
                k: checked[k]
                for k in (
                    "edition",
                    "stations",
                    "count",
                    "first",
                    "last",
                    "grid_last",
                    "grid_scaled_through",
                )
            }
        )
    )


if __name__ == "__main__":
    main()
