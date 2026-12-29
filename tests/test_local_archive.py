"""Synthetic data only, including synthetic journal records."""

import gzip
import hashlib
from pathlib import Path
from types import SimpleNamespace

import pytest

from scripts import local_archive as archive

IMAGE = "phase2e/311/1234567890/research.duckdb"
ROUTE = "ai/transit/20260101T000000Z/route-scan"
LEDGER = "ai/autonomous/usage-v2.jsonl"


def _write(path: Path, data: bytes, mode: int = 0o644) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    path.chmod(mode)


def test_private_incremental_round_trip(tmp_path: Path) -> None:
    root, store, target = tmp_path / "src", tmp_path / "archive", tmp_path / "out"
    data = b"synthetic" * 200000
    _write(root / IMAGE, data, 0o400)
    _write(root / ROUTE, data, 0o755)
    _write(root / LEDGER, b"{}\n")
    _write(root / "ai/phase1a2-reservations.jsonl", b"{}\n")
    for excluded in [
        "ai/server/active",
        "ai/autonomous/tmp/cache",
        "ai/acs/secret.log",
        "ai/transit/screen.png",
        "ai/transit-history/probe/uv-cache/file",
        ".env",
    ]:
        _write(root / excluded, b"excluded")
    files = archive.inventory(root)
    assert len(files) == 4
    assert files[IMAGE] == dict(size=len(data), mode=0o400, sha256=hashlib.sha256(data).hexdigest())
    archive.pack(root, store, files)
    obj = store / "objects" / files[IMAGE]["sha256"]
    assert len(list(obj.parent.iterdir())) == 2
    assert obj.stat().st_size < len(data) and not obj.samefile(root / IMAGE)
    assert obj.stat().st_mode & 0o777 == 0o600
    inode = obj.stat().st_ino
    _write(root / LEDGER, b"{}\n{}\n")
    archive.pack(root, store, archive.inventory(root))
    assert obj.stat().st_ino == inode and len(list(obj.parent.iterdir())) == 3
    archive.verify(store, files)
    archive.unpack(store, files, target)
    assert archive.inventory(target) == files
    assert (target / LEDGER).read_bytes() == b"{}\n"
    assert (target / ROUTE).stat().st_mode & 0o777 == 0o700
    assert (target / LEDGER).stat().st_mode & 0o777 == 0o600
    with pytest.raises(ValueError, match="new directory"):
        archive.unpack(store, files, target)


@pytest.mark.parametrize(
    "name",
    [
        "/tmp/x",
        ".env",
        "ai/autonomous/unknown",
        "ai/acs/../../other",
        "ai/acs//other",
        "ai/acs/./other",
        "ai/acs/.env",
        "ai/acs/foo\\bar",
        "ai/acs/foo\x00bar",
    ],
)
def test_invalid_member(tmp_path: Path, name: str) -> None:
    with pytest.raises(ValueError, match="entry"):
        archive.unpack(
            tmp_path, {name: dict(size=0, sha256="0" * 64, mode=0o600)}, tmp_path / "out"
        )


@pytest.mark.parametrize(
    "change",
    [{"mode": 0o777}, {"mode": 0o700}, {"size": True}, {"size": -1}, {"sha256": "../secret"}],
)
def test_invalid_metadata(tmp_path: Path, change: dict) -> None:
    spec = dict(size=0, sha256="0" * 64, mode=0o600)
    with pytest.raises(ValueError, match="metadata"):
        archive.verify(tmp_path, {IMAGE: spec | change})


def test_changed_source_or_tampered_archive(tmp_path: Path) -> None:
    root, store, target = tmp_path / "src", tmp_path / "archive", tmp_path / "out"
    _write(root / IMAGE, b"sample")
    files = archive.inventory(root)
    _write(root / IMAGE, b"edited")
    with pytest.raises(ValueError, match="changed"):
        archive.pack(root, store, files)
    assert not list((store / "objects").iterdir())
    _write(root / IMAGE, b"sample")
    archive.pack(root, store, files)
    obj = store / "objects" / files[IMAGE]["sha256"]
    obj.write_bytes(gzip.compress(b"edited"))
    with pytest.raises(ValueError, match="checksum"):
        archive.pack(root, store, files)
    with pytest.raises(ValueError, match="checksum"):
        archive.verify(store, files)
    with pytest.raises(ValueError, match="checksum"):
        archive.unpack(store, files, target)
    assert not target.exists()
    obj.write_bytes(gzip.compress(b"sample")[:-1])
    with pytest.raises(ValueError, match="compressed"):
        archive.unpack(store, files, target)
    assert not target.exists()


def test_links_rejected(tmp_path: Path) -> None:
    root, store = tmp_path / "src", tmp_path / "archive"
    _write(root / IMAGE, b"sample")
    files = archive.inventory(root)
    archive.pack(root, store, files)
    (root / IMAGE).with_name("bad").symlink_to(tmp_path)
    with pytest.raises(ValueError, match="Linked"):
        archive.inventory(root)
    alias = tmp_path / "alias"
    alias.symlink_to(store)
    with pytest.raises(ValueError, match="Linked"):
        archive.verify(alias, files)
    with pytest.raises(ValueError, match="Linked"):
        archive.unpack(store, files, alias / "out")


def test_capacity_before_writing(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    root, store = tmp_path / "src", tmp_path / "archive"
    _write(root / IMAGE, b"sample")
    files = archive.inventory(root)
    monkeypatch.setattr(archive.shutil, "disk_usage", lambda _: SimpleNamespace(free=0))
    with pytest.raises(ValueError, match="space"):
        archive.pack(root, store, files)
    with pytest.raises(ValueError, match="space"):
        archive.unpack(store, files, tmp_path / "out")
    assert not (tmp_path / "out").exists()
