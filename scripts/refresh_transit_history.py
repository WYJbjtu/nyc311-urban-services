"""Explicit historical MTA refresh. Never acquire via the application or during import."""

import argparse
import json
import os
import re
import shutil
import time
from datetime import UTC, date, datetime
from pathlib import Path

import duckdb

from scripts.transit_history_sources import (
    HOURLY,
    ROOT,
    SMALL,
    SOURCES,
    SUBWAY,
    capacity,
    digest,
    download_hourly,
    download_samples,
    download_small,
    download_stations,
    metadata,
    months,
    now,
    store,
)
from scripts.transit_history_verify import inspect, load, read, require


def directory(edition: str) -> Path:
    require(bool(re.fullmatch(r"\d{8}T\d{6}\.\d{6}Z", edition)), "bad history edition")
    folder = ROOT / edition
    require(folder.resolve() == folder, "linked history path")
    return folder


def accepted() -> dict:
    pointer = ROOT / "accepted.json"
    require(pointer.resolve() == pointer, "linked history pointer")
    return read(pointer)


def resolve(ref: dict) -> tuple[Path, dict]:
    folder = directory(ref["edition"])
    file = folder / "manifest.json"
    require(file.resolve() == file and digest(file) == ref["sha256"], "invalid history manifest")
    data = read(file)
    db = folder / "history.duckdb"
    require(
        data["status"]["edition"] == folder.name and db.resolve() == db and db.is_file(),
        "invalid history database",
    )
    return folder, data


def active() -> Path:
    return resolve(accepted())[0] / "history.duckdb"


def status() -> dict:
    if not (ROOT / "accepted.json").exists():
        return {"available": False, "edition": "", "sources": []}
    return resolve(accepted())[1]["status"]


def version(info: dict) -> dict:
    return {k: info[k] for k in ("rowsUpdatedAt", "viewLastModified", "tableId")}


def check() -> dict:
    previous = resolve(accepted())[1] if (ROOT / "accepted.json").exists() else {}
    result = {}
    sources = metadata(SOURCES)
    requested = coverage(sources)
    for source, info in sources.items():
        acquired = previous.get("partitions", {}).get(source, [])
        result[source] = dict(
            changed=previous.get("versions", {}).get(source) != version(info),
            latest=info["columns"][0]["cachedContents"]["largest"][:10],
            pending=len(set(requested[source]) - set(acquired)),
        )
    return {"checked": now(), "sources": result}


def inventory(folder: Path) -> dict:
    files = [folder / "history.duckdb", *(folder / "raw").iterdir()]
    require(all(p.resolve() == p and p.is_file() for p in files), "linked or missing history file")
    return {
        str(p.relative_to(folder)): {"bytes": p.stat().st_size, "sha256": digest(p)} for p in files
    }


def verify(ref: dict) -> dict:
    folder, manifest = resolve(ref)
    require(inventory(folder) == manifest["artifacts"], "invalid historical artifact")
    with duckdb.connect(str(folder / "history.duckdb"), read_only=True) as db:
        db.execute("SET threads=2")
        db.execute("SET memory_limit='768MB'")
        for summary in manifest["status"]["sources"]:
            source = summary["id"]
            actual, checks = inspect(db, folder / "raw", source, manifest["partitions"][source])
            require(
                actual == summary and checks == manifest["checks"][source],
                f"{source} validation mismatch",
            )
    return manifest["status"]


def switch(candidate: dict) -> None:
    path = ROOT / "accepted.json"
    previous = None
    if path.exists():
        current = accepted()
        previous = {"edition": current["edition"], "sha256": current["sha256"]}
    if candidate != previous:
        store(path, dict(candidate, previous=previous))


def coverage(info: dict) -> dict[str, list[str]]:
    result = {source: ["rows"] for source in SMALL}
    for source in HOURLY:
        last = date.fromisoformat(info[source]["columns"][0]["cachedContents"]["largest"][:10])
        result[source] = [str(d)[:7] for d in months(last)]
    return result


def stage(info: dict) -> Path:
    """Resume completed source partitions only if the upstream revision is unchanged."""
    folder = ROOT / "capture"
    require(folder.resolve() == folder, "linked staging area")
    folder.mkdir(mode=0o700, exist_ok=True)
    require(not any(p.is_symlink() for p in folder.iterdir()), "linked staging file")
    capacity(folder)
    for source, details in info.items():
        marker = folder / f"{source}.json"
        old_files = list(folder.glob(f"{source}-*"))
        if (marker.exists() and version(read(marker)) != version(details)) or (
            not marker.exists() and old_files
        ):
            retired = ROOT / "superseded" / datetime.now(UTC).strftime("%Y%m%dT%H%M%S.%fZ")
            require(retired.resolve() == retired, "linked superseded data path")
            retired.mkdir(mode=0o700, parents=True)
            for file in old_files:
                file.rename(retired / file.name)
            if marker.exists():
                marker.rename(retired / marker.name)
        if not marker.exists():
            store(marker, details)
    return folder


def snapshot(folder: Path, capture: Path, source: str, parts: list[str]) -> None:
    extra = ["sample"] if source in HOURLY else ["check"]
    if source == SUBWAY:
        extra.append("stations")
    meta = f"{source}.json"
    require((capture / meta).resolve() == capture / meta, "linked historical metadata")
    shutil.copyfile(capture / meta, folder / meta)
    for key in [*parts, *extra]:
        stem = f"{source}-{key}"
        for name in [stem + ".csv.gz", stem + ".json"]:
            require((capture / name).resolve() == capture / name, "linked historical input")
            shutil.copyfile(capture / name, folder / name)
        require(
            read(folder / f"{stem}.json")["sha256"] == digest(folder / f"{stem}.csv.gz"),
            f"{stem}: source changed while staging",
        )


def publish(capture: Path, parts: dict[str, list[str]]) -> dict:
    """Publish a consistent image, including exact partition coverage for the initial load."""
    capacity(capture)
    started = time.monotonic()
    before = {s: read(capture / f"{s}.json") for s in parts}
    after = metadata(tuple(parts))
    versions = {s: version(d) for s, d in before.items()}
    require(
        versions == {s: version(d) for s, d in after.items()}, "source revised; resume acquisition"
    )
    root = directory(datetime.now(UTC).strftime("%Y%m%dT%H%M%S.%fZ"))
    root.mkdir(mode=0o700)
    raw = root / "raw"
    raw.mkdir(mode=0o700)
    summary = []
    checks = {}
    with duckdb.connect(str(root / "history.duckdb")) as db:
        db.execute("SET threads=2")
        db.execute("SET memory_limit='768MB'")
        for source, partitions in parts.items():
            snapshot(raw, capture, source, partitions)
            load(db, raw, source, partitions)
            row, checks[source] = inspect(db, raw, source, partitions)
            summary.append(row)
    if (ROOT / "accepted.json").exists():
        previous = resolve(accepted())[1]
        for old in previous["status"]["sources"]:
            new = next((s for s in summary if s["id"] == old["id"]), None)
            require(
                new is not None
                and new["last"] >= old["last"]
                and new["first"] <= old["first"]
                and set(previous["partitions"][old["id"]]) <= set(parts[old["id"]]),
                f"{old['id']} coverage regressed; review before activation",
            )
    status_data = dict(available=True, edition=root.name, sources=summary)
    manifest = root / "manifest.json"
    store(
        manifest,
        dict(
            status=status_data,
            versions=versions,
            partitions=parts,
            checks=checks,
            artifacts=inventory(root),
            validated=now(),
            build_seconds=round(time.monotonic() - started, 3),
        ),
    )
    candidate = dict(edition=root.name, sha256=digest(manifest))
    verify(candidate)
    switch(candidate)
    return status_data


def refresh() -> dict:
    info = metadata(SOURCES)
    requested = coverage(info)
    if (ROOT / "accepted.json").exists():
        pointer = accepted()
        _, manifest = resolve(pointer)
        if (
            manifest["versions"] == {s: version(d) for s, d in info.items()}
            and manifest["partitions"] == requested
        ):
            print("No revision; verifying accepted history only.")
            return verify(pointer)
    folder = stage(info)
    download_small(folder)
    download_samples(folder, info)
    download_stations(folder, info)
    download_hourly(folder, info)
    return publish(folder, requested)


def run(action: str) -> dict:
    require(ROOT.resolve() == ROOT, "linked history root")
    ROOT.mkdir(mode=0o700, parents=True, exist_ok=True)
    if action == "check":
        return check()
    if action == "refresh":
        return refresh()
    pointer = accepted()
    if action == "rollback" and pointer["previous"]:
        result = verify(pointer["previous"])
        switch(pointer["previous"])
        return result
    if action == "rollback":
        print("No previous edition; retained current history.")
    return verify(pointer)


if __name__ == "__main__":
    os.umask(0o077)
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("check", "refresh", "verify", "rollback"))
    print(json.dumps(run(parser.parse_args().action), indent=2))
