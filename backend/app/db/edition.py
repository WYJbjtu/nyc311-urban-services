"""Immutable research versions. Paths never come from an HTTP request or a database URL."""

import hashlib
import json
import os
import re
from functools import cache
from pathlib import Path

from backend.app.local_paths import DATA

ROOT = DATA / "phase2e/311"
POINTER = ROOT / "accepted.json"


def research() -> bool:
    return os.getenv("CITYQUERY_RESEARCH") == "1"


@cache
def _pinned(path: Path) -> bytes:
    return path.read_bytes()


def reference_pointer(path: Path) -> bytes:
    """Pin small, replaceable reference pointers, not their payload or checksums."""
    return _pinned(path) if research() else path.read_bytes()


def sha256(path: Path) -> str:
    with path.open("rb") as file:
        return hashlib.file_digest(file, "sha256").hexdigest()


def directory(release: str) -> Path:
    if not re.fullmatch("[0-9]{10}", release) or (ROOT / release).resolve() != ROOT / release:
        raise ValueError("Expected a local research edition")
    return ROOT / release


def resolve(ref: dict) -> tuple[Path, dict]:
    root = directory(ref["release"])
    manifest = root / "accepted.json"
    if manifest.is_symlink() or sha256(manifest) != ref["sha256"]:
        raise ValueError("Invalid 311 edition receipt")
    meta = json.loads(manifest.read_bytes())
    if (
        meta["release"] != root.name
        or meta["source_key"] != "nyc-open-data:erm2-nwe9"
        or not meta["complete_months"]
        or not meta["controls"]
    ):
        raise ValueError("Invalid research provenance")
    return root / "research.duckdb", meta


@cache
def accepted() -> tuple[Path, dict]:
    # A server process pins its vocabulary and immutable database together. A refresh
    # publishes for the NEXT launch, not half way through an investigation.
    return resolve(json.loads(POINTER.read_bytes())["current"])


def stamp(path: Path) -> tuple[int, int, int]:
    if path.is_symlink() or not path.is_file():
        raise ValueError("Invalid database location")
    stat = path.stat()
    return stat.st_ino, stat.st_ctime_ns, stat.st_size


def attest(path: Path, meta: dict) -> tuple[int, int, int]:
    before = stamp(path)
    if before[2] != meta["bytes"] or sha256(path) != meta["sha256"] or stamp(path) != before:
        raise ValueError("Research database differs from the accepted image")
    return before
