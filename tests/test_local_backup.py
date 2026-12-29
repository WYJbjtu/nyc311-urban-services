"""Private synthetic editions; no Docker, service probes or database connections."""

import json
from argparse import Namespace
from pathlib import Path
from unittest.mock import Mock

import pytest

from backend.app import local_paths
from scripts import local_backup as backup

IMAGE = "phase2e/311/accepted.json"
STATE = "ai/autonomous/usage-v2.jsonl"


def dump(path: Path) -> dict:
    path.write_bytes(b"synthetic")
    return {"count": 3}


@pytest.fixture(autouse=True)
def isolated(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    root = tmp_path / ".local"
    monkeypatch.delenv("CITYQUERY_DATA_DIR", raising=False)
    for module in (backup, local_paths):
        monkeypatch.setattr(module, "PROJECT", tmp_path)
        monkeypatch.setattr(module, "LOCAL", root)
    monkeypatch.setattr(backup, "CONTROL", root / "cityquery")
    monkeypatch.setattr(backup, "STORE", root / "backups")
    monkeypatch.setattr(backup, "DATA", root)
    monkeypatch.setattr(backup, "pg", Mock(dump=Mock(side_effect=dump)))
    monkeypatch.setattr(
        backup, "inspect_data", lambda path: json.loads((path / IMAGE).read_bytes())
    )
    monkeypatch.setattr(backup, "owner", Mock(return_value=None))
    monkeypatch.setattr(backup, "port_free", Mock(return_value=True))
    for key in ("revision", "source", "frontend_source"):
        monkeypatch.setattr(backup, key, lambda: "example")
    backup.CONTROL.mkdir(parents=True)
    for path in (
        tmp_path / "uv.lock",
        tmp_path / "frontend/package-lock.json",
        root / IMAGE,
        root / STATE,
    ):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text('{"edition":"v1"}')


def test_two_part_restore_preserves_current_state() -> None:
    key = backup.save(backup.DATA, postgres=True)
    manifest = backup.read(key)
    assert manifest["data"] == {"edition": "v1"} and set(manifest["files"]) == {IMAGE, STATE}
    (backup.DATA / STATE).write_text("later")
    target = backup.store_path("copy")
    backup.restore(key, target, True)
    assert (backup.DATA / STATE).read_text() == "later"
    assert (target / STATE).read_text() == '{"edition":"v1"}'
    backup.pg.restore.assert_called_once_with(
        backup.postgres_file(manifest["postgres"]), {"count": 3}
    )
    with pytest.raises(backup.Problem):
        backup.restore(key, target, True)
    assert backup.pg.restore.call_count == 1 and not (backup.CONTROL / "store").exists()


def test_verification_precedes_restore() -> None:
    key = backup.save(backup.DATA, postgres=True)
    target = backup.store_path("copy")
    backup.postgres_file(backup.read(key)["postgres"]).write_bytes(b"corrupt")
    with pytest.raises(backup.Problem, match="integrity"):
        backup.restore(key, target, True)
    assert not target.exists()
    backup.pg.restore.assert_not_called()
    (backup.STORE / f"{key}.json").write_text("{}")
    for invalid in (key, "../escape"):
        with pytest.raises(backup.Problem):
            backup.restore(invalid, target, False)
    assert not target.exists()


def test_migration_and_explicit_rollback(monkeypatch: pytest.MonkeyPatch) -> None:
    args = Namespace(command="data", action="migrate", name="copy", apply=False)
    backup.manage(args)
    dest = backup.store_path(args.name)
    assert not dest.exists() and not backup.STORE.exists()
    args.apply = True
    backup.manage(args)
    (report,) = backup.CONTROL.glob("migration-*.json")
    key = json.loads(report.read_bytes())["manifest"]
    with pytest.raises(backup.Problem):
        backup.restore(key, None, True)
    assert backup.archive.inventory(dest) == backup.archive.inventory(backup.DATA)
    assert local_paths.resolve_data(None) == backup.DATA
    with pytest.raises(backup.Problem):
        backup.manage(args)
    backup.select("copy")
    backup.select("copy")
    assert local_paths.resolve_data(None) == dest
    monkeypatch.setenv("CITYQUERY_DATA_DIR", ".local")
    with pytest.raises(backup.Problem):
        backup.select("original")
    assert local_paths.resolve_data(None) == dest
    monkeypatch.delenv("CITYQUERY_DATA_DIR")
    backup.select("original")
    assert local_paths.resolve_data(None) == backup.DATA and dest.exists()
    assert len(list(backup.CONTROL.glob("switch-*.json"))) == 2
    backup.pg.dump.assert_not_called()


def test_busy_or_unverified_store_is_never_activated(monkeypatch: pytest.MonkeyPatch) -> None:
    args = Namespace(command="backup", files_only=True)
    backup.owner.return_value = {"pid": 1}
    with pytest.raises(backup.Problem):
        backup.manage(args)
    backup.owner.return_value = None
    with backup.maintenance(backup.DATA), pytest.raises(BlockingIOError):
        backup.manage(args)
    assert not backup.STORE.exists()
    key = backup.save(backup.DATA, postgres=False)
    monkeypatch.setattr(backup, "inspect_data", lambda _: {"edition": "wrong"})
    with pytest.raises(backup.Problem, match="inactive"):
        backup.restore(key, backup.store_path("trial"), False)
    assert local_paths.resolve_data(None) == backup.DATA
