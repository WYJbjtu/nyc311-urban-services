"""Local CLI for offline audit, safe publication, rollback and explicit acquisition."""

import argparse
import os
from pathlib import Path

import duckdb
import httpx

from backend.app.db.edition import POINTER, ROOT, attest, directory, resolve, sha256
from backend.app.db.research import CONFIG
from etl.fetch_nyc311 import atomic, canonical
from scripts.build311 import audit, build, load, raw, require
from scripts.capture311 import capture, now, source
from scripts.check311 import compare


def verify(ref: dict) -> dict:
    image, meta = resolve(ref)
    attest(image, meta)
    folder = image.parent
    plan = load(folder / "scope.json")
    require(
        sha256(folder / "scope.json") == meta["plan"]
        and sha256(ROOT / "dictionary.xlsx") == plan["dictionary"],
        "invalid plan or dictionary",
    )
    _, manifests = raw(folder, plan)
    require(manifests == meta["manifests"], "changed manifests")
    for m in manifests:
        check = load(folder / f"{m}.stage.json")
        require(
            check["manifest"] == manifests[m]
            and sha256(folder / f"{m}.parquet") == check["sha256"],
            "changed normalized batch",
        )
    controls = {k: load(folder / f"control-{k}.json")["rows"] for k in meta["controls"]}
    with duckdb.connect(str(image), read_only=True, config=CONFIG) as db:
        audit(db, meta)
        require(compare(db, controls) == meta["controls"], "control mismatch")
    print(
        "Verified",
        meta["edition"],
        meta["count"],
        "requests;",
        meta["first"],
        meta["last"],
        flush=True,
    )
    return meta


def activate(ref: dict) -> None:
    verify(ref)
    previous = load(POINTER)["current"] if POINTER.exists() else None
    if previous == ref:
        print("Unchanged; no activation")
        return
    atomic(POINTER, canonical(dict(current=ref, previous=previous, at=now())))
    print("Activated", ref["release"], "for the next launch")


def publish(folder: Path) -> None:
    ref = {"release": folder.name, "sha256": sha256(folder / "accepted.json")}
    activate(ref)


def run(action: str) -> None:
    os.umask(0o077)
    state = load(POINTER) if POINTER.exists() else {}
    ref = state.get("current")
    if action == "verify":
        require(bool(ref), "No accepted research image")
        verify(ref)
        return
    if action == "rollback":
        require(
            bool(state.get("previous")),
            "No earlier verified research image; never fall back to PostgreSQL",
        )
        activate(state["previous"])
        return
    folder = capture(check=True)
    print("Current release:", ref["release"] if ref else "not installed")
    if action == "check":
        print("Available update:", not ref or folder.name != ref["release"])
        return
    if ref and ref["release"] == folder.name:
        path, meta = resolve(ref)
        attest(path, meta)
        print("Unchanged; no acquisition", meta["edition"], meta["count"])
        return
    require(not ref or folder.name > ref["release"], "Release regressed; use an explicit rollback")
    if not (folder / "accepted.json").exists():
        previous = directory(ref["release"]) if ref else None
        if not (folder / "captured.json").exists():
            require(capture() == folder, "Source changed since check; recheck before building")
        plan = load(folder / "scope.json")
        require(
            str(plan["release"]) == folder.name and plan.get("previous") == ref,
            "Unsealed candidate has a different release or parent; review before resuming",
        )
        build(folder, previous)
    with httpx.Client(timeout=60) as client:
        require(str(source(client)["rowsUpdatedAt"]) == folder.name, "source changed during build")
    publish(folder)


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("action", choices=["refresh", "check", "verify", "rollback"])
    run(p.parse_args().action)
