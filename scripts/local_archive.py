"""Private research files. Call under the local maintenance lock with writers stopped."""

import gzip
import hashlib
import os
import re
import shutil
import tempfile
import zlib
from collections.abc import Iterator
from pathlib import Path
from typing import BinaryIO

# Include rollback editions and acquisition receipts alongside the accepted images.
# Never walk the entire worktree, .local, AI experiments or a backup directory.
TREES = (
    "phase2e/311",
    "atlas/base",
    *(
        "ai/" + name
        for name in (
            "acs acs1 acs-geo weather weather-extra weather-versions hpd market fmr safmr "
            "rent-geo places pedestrian transit transit-history refinement/discovery "
            "refinement/streets phase2c/geo"
        ).split()
    ),
)
JOURNAL = re.compile(
    r"ai/(?:(?:phase[1-9][a-z0-9]*|autonomous|final-live|final-gate|integrated|refinement)/)?"
    r"(?:runs|usage-v2|phase1a2-reservations|manual-review|offline-ui|ui-runs|ledger-prefix)\.jsonl"
)
GEO = "phase3b-geo/verified.json"
Files = dict[str, dict]


def _plain(path: Path) -> Path:
    if path.resolve() != path.absolute():
        raise ValueError("Linked or non-canonical storage path")
    return path


def _allowed(name: str) -> bool:
    if not isinstance(name, str) or not re.fullmatch(
        r"[A-Za-z0-9_#.-]+(?:/[A-Za-z0-9_#.-]+)*", name
    ):
        return False
    if any(p.startswith(".") or p in {"__pycache__", "node_modules"} for p in name.split("/")):
        return False
    return bool(
        name == GEO
        or JOURNAL.fullmatch(name)
        or (
            name.startswith(tuple(t + "/" for t in TREES))
            and not name.startswith("ai/transit-history/probe/")
            and not name.endswith((".log", ".tmp", ".part", ".pyc", ".png", ".jpg", ".webp"))
        )
    )


def _sources(root: Path) -> Iterator[Path]:
    if not _plain(root).is_dir():
        raise ValueError("Missing data directory")
    for tree in TREES:
        base = _plain(root / tree)
        if not base.exists():
            continue
        if not base.is_dir():
            raise ValueError("Expected a data directory")
        for folder, dirs, files in base.walk(on_error=_raise):
            if folder == root / "ai/transit-history" and "probe" in dirs:
                dirs.remove("probe")
            for name in files:
                path = folder / name
                if path.is_symlink():
                    raise ValueError("Linked research file")
                if _allowed(path.relative_to(root).as_posix()):
                    yield path
    if _plain(root / GEO).exists():
        yield root / GEO
    for pattern in ("ai/*.jsonl", "ai/*/*.jsonl"):
        for path in root.glob(pattern):
            if JOURNAL.fullmatch(path.relative_to(root).as_posix()):
                yield _plain(path)


def _raise(error: OSError) -> None:
    raise error


def _read(path: Path) -> BinaryIO:
    if not _plain(path).is_file():
        raise ValueError("Expected a regular file")
    return os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW), "rb")


def _copy(source: BinaryIO, output: BinaryIO | None, size: int) -> str:
    digest = hashlib.sha256()
    while chunk := source.read(1024 * 1024):
        size -= len(chunk)
        if size < 0:
            raise ValueError("Size mismatch")
        digest.update(chunk)
        if output is not None:
            output.write(chunk)
    if size:
        raise ValueError("Truncated data")
    return digest.hexdigest()


def _validate(files: Files) -> dict[str, int]:
    if not isinstance(files, dict) or not files:
        raise ValueError("Empty or invalid inventory")
    sizes: dict[str, int] = {}
    for name, spec in files.items():
        if (
            not _allowed(name)
            or not isinstance(spec, dict)
            or set(spec) != {"size", "sha256", "mode"}
        ):
            raise ValueError("Invalid archive entry")
        digest, size, mode = spec["sha256"], spec["size"], spec["mode"]
        if (
            not isinstance(digest, str)
            or not re.fullmatch("[a-f0-9]{64}", digest)
            or type(size) is not int
            or size < 0
            or sizes.setdefault(digest, size) != size
            or type(mode) is not int
            or (
                mode not in (0o400, 0o600)
                and not (
                    mode in (0o500, 0o700)
                    and re.fullmatch(r"ai/transit/\d{8}T\d{6}Z/route-scan", name)
                )
            )
        ):
            raise ValueError("Invalid object metadata")
    return sizes


def inventory(root: Path) -> Files:
    files = {}
    for path in _sources(root):
        with _read(path) as source:
            stat = os.fstat(source.fileno())
            files[path.relative_to(root).as_posix()] = dict(
                size=stat.st_size,
                mode=stat.st_mode & 0o700,
                sha256=_copy(source, None, stat.st_size),
            )
    _validate(files)
    return files


def _space(directory: Path, total: int) -> None:
    if shutil.disk_usage(directory).free < total + total // 100 + 64 * 1024**2:
        raise ValueError("Insufficient free space for archive operation")


def _extract(obj: Path, size: int, output: BinaryIO | None = None) -> None:
    try:
        with _read(obj) as raw, gzip.GzipFile(fileobj=raw, mode="rb") as source:
            if not os.fstat(raw.fileno()).st_size or _copy(source, output, size) != obj.name:
                raise ValueError("Archive checksum mismatch")
    except (EOFError, gzip.BadGzipFile, zlib.error):
        raise ValueError("Invalid compressed object") from None


def verify(store: Path, files: Files) -> None:
    for digest, size in _validate(files).items():
        _extract(store / "objects" / digest, size)


def pack(root: Path, store: Path, files: Files) -> None:
    sizes = _validate(files)
    objects = _plain(store / "objects")
    objects.mkdir(mode=0o700, parents=True, exist_ok=True)
    _space(objects, sum(n for k, n in sizes.items() if not _plain(objects / k).exists()))
    for name, spec in files.items():
        digest = spec["sha256"]
        if digest not in sizes:
            continue
        size = sizes.pop(digest)
        obj = objects / digest
        if obj.exists():
            _extract(obj, size)
            continue
        with tempfile.NamedTemporaryFile(dir=objects) as temp:
            with (
                _read(root / name) as source,
                gzip.GzipFile("", "wb", compresslevel=1, fileobj=temp, mtime=0) as out,
            ):
                if _copy(source, out, size) != digest:
                    raise ValueError("Source changed during backup")
            temp.flush()
            os.fsync(temp.fileno())
            # Atomic publication without overwriting an existing object or linking to source.
            os.link(temp.name, obj)
            _extract(obj, size)
    if inventory(root) != files:
        raise ValueError("Inventory changed during backup")


def unpack(store: Path, files: Files, target: Path) -> None:
    _validate(files)
    if _plain(target).exists():
        raise ValueError("Restore requires a new directory")
    target.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    _space(target.parent, sum(s["size"] for s in files.values()))
    with tempfile.TemporaryDirectory(dir=target.parent) as temp:
        stage = Path(temp)
        for name, spec in files.items():
            path = stage / name
            path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            with path.open("xb") as out:
                _extract(store / "objects" / spec["sha256"], spec["size"], out)
                os.fchmod(out.fileno(), spec["mode"])
        if inventory(stage) != files:
            raise ValueError("Restored files differ from inventory")
        target.mkdir(mode=0o700)
        stage.replace(target)
