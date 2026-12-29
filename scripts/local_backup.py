"""Offline maintenance. Immutable manifests, private compressed objects, no overwrite."""

import argparse
import fcntl
import json
import os
import re
import shutil
import sys
import tempfile
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path
from uuid import uuid4

from backend.app.local_paths import DATA, LOCAL, PROJECT, store_path
from scripts import local_archive as archive
from scripts import local_postgres as pg
from scripts.local_runtime import (
    CONTROL,
    Problem,
    digest,
    frontend_source,
    inspect_data,
    owner,
    port_free,
    revision,
    source,
    write,
)

STORE = LOCAL / "backups"


@contextmanager
def maintenance(data: Path) -> Iterator[None]:
    if not data.is_dir():
        raise Problem("Missing data directory. Restore a backup first.")
    lock = data / "phase2e/maintenance/active.lock"
    if lock.resolve() != lock:
        raise Problem("Linked maintenance lock.")
    lock.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    with lock.open("a") as handle:
        fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        yield


def postgres_file(meta: dict) -> Path:
    sha = meta["sha256"]
    if not re.fullmatch("[a-f0-9]{64}", sha):
        raise Problem("Invalid PostgreSQL digest.")
    file = STORE / "postgres" / f"{sha}.dump"
    if file.resolve() != file or digest(file) != sha:
        raise Problem("PostgreSQL archive integrity check failed.")
    return file


def save(data: Path, *, postgres: bool) -> str:
    with maintenance(data):
        report = inspect_data(data)
        files = archive.inventory(data)
        print(f"Checking {len(files):,} files and storing new objects…", flush=True)
        archive.pack(data, STORE, files)
        db = None
        if postgres:
            print("Dumping verified nyc311-platform/db…", flush=True)
            folder = STORE / "postgres"
            if folder.resolve() != folder:
                raise Problem("Linked PostgreSQL backup path.")
            folder.mkdir(mode=0o700, exist_ok=True)
            with tempfile.TemporaryDirectory(dir=folder) as stage:
                tmp = Path(stage) / "archive.dump"
                expected = pg.dump(tmp)
                sha = digest(tmp)
                path = folder / f"{sha}.dump"
                if not path.exists():
                    os.link(tmp, path)
                db = {"sha256": sha, "snapshot": expected}
                postgres_file(db)
        locks = {p: digest(PROJECT / p) for p in ("uv.lock", "frontend/package-lock.json")}
        manifest = dict(
            format=1,
            created=datetime.now(UTC).isoformat(),
            revision=revision(),
            python=sys.version.split()[0],
            node=24,
            code=source(),
            frontend=frontend_source(),
            locks=locks,
            mode="research",
            port=18733,
            data=report,
            files=files,
            postgres=db,
        )
        path = STORE / f"{uuid4().hex}.partial"
        with path.open("x") as stream:
            json.dump(manifest, stream, sort_keys=True)
            stream.flush()
            os.fsync(stream.fileno())
        key = digest(path)
        os.link(path, STORE / f"{key}.json")
        path.unlink()
        print(f"Backup {key}\n{STORE} (keep the whole directory)")
        return key


def read(key: str) -> dict:
    if not re.fullmatch("[a-f0-9]{64}", key):
        raise Problem("Supply a trusted 64-character manifest digest.")
    path = STORE / f"{key}.json"
    if path.resolve() != path or digest(path) != key:
        raise Problem("Manifest checksum failed.")
    result = json.loads(path.read_bytes())
    if result["format"] != 1 or result["mode"] != "research":
        raise Problem("Unsupported backup format.")
    return result


def restore(key: str, target: Path | None, postgres: bool) -> None:
    manifest = read(key)
    db = manifest["postgres"]
    if postgres and not db:
        raise Problem("No PostgreSQL backup in this manifest.")
    if postgres:
        path = postgres_file(db)
    if target:
        if target.exists():
            raise Problem("Choose a new restore directory. No existing store will be overwritten.")
        print(f"Restoring to new directory {target}…", flush=True)
        archive.unpack(STORE, manifest["files"], target)
        if inspect_data(target) != manifest["data"]:
            raise Problem("Restored database or version checks failed. Target remains inactive.")
        print(f"Verified {len(manifest['files'])} files, database and catalogue. No switch.")
    if postgres:
        print("Restoring to an isolated nyc311_m1_test_* database…", flush=True)
        name = pg.restore(path, db["snapshot"])
        print(f"Isolated PostgreSQL restore verified: {name}")


def select(name: str) -> None:
    if "CITYQUERY_DATA_DIR" in os.environ:
        raise Problem("Unset CITYQUERY_DATA_DIR before switching stores.")
    target = LOCAL if name == "original" else store_path(name)
    pointer = CONTROL / "store"
    with maintenance(target):
        result = inspect_data(target)
        previous = pointer.read_text().strip() if pointer.exists() else "original"
        if previous == name:
            print("Already selected.")
            return
        write(
            CONTROL / f"switch-{uuid4().hex}.json",
            dict(previous=previous, selected=name, edition=result["edition"]),
        )
        if target == LOCAL:
            pointer.unlink()
        else:
            with tempfile.NamedTemporaryFile(dir=CONTROL, delete=False) as out:
                out.write(name.encode("ascii"))
                out.flush()
                os.fsync(out.fileno())
            Path(out.name).replace(pointer)
        print(f"Selected {target}. Rollback via ./data-local select {previous}")


def manage(args: argparse.Namespace) -> None:
    if STORE.resolve() != STORE:
        raise Problem("Linked backup store.")
    if args.command == "restore":
        if args.target == "original" or not (args.target or args.postgres_test):
            raise Problem("Use --target NAME for a new store or --postgres-test for a new DB.")
        restore(args.key, store_path(args.target) if args.target else None, args.postgres_test)
        return
    if owner() or not port_free():
        raise Problem("Stop CityQuery before taking a consistent backup or changing data.")
    if args.command == "backup":
        save(DATA, postgres=not args.files_only)
    elif args.action == "select":
        select(args.name)
    else:
        target = store_path(args.name)
        if target.exists() or args.name == "original":
            raise Problem("Choose a new store name.")
        files = archive.inventory(DATA)
        total = sum(row["size"] for row in files.values())
        free = shutil.disk_usage(LOCAL).free
        print(f"{DATA} -> {target}: {len(files)} files, {total} B + backup, {free} B free")
        if args.apply:
            key = save(DATA, postgres=False)
            restore(key, target, False)
            write(
                CONTROL / f"migration-{key}.json",
                dict(
                    source=str(DATA.relative_to(PROJECT)),
                    target=str(target.relative_to(PROJECT)),
                    manifest=key,
                    files=len(files),
                    bytes=total,
                ),
            )
            print(f"Activate separately with ./data-local select {args.name}")
        else:
            print(
                "Dry run. Pass --apply to back up, copy and validate. The original stays in place."
            )
