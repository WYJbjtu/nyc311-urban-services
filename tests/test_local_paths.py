"""Local storage resolution is independent of the launching shell and never initializes data."""

import os
import subprocess
import sys
from pathlib import Path

import pytest

from backend.app import local_paths as paths
from backend.app.ai import billing
from backend.app.api import ai


@pytest.fixture
def local(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setattr(paths, "PROJECT", tmp_path)
    monkeypatch.setattr(paths, "LOCAL", tmp_path / ".local")
    return paths.LOCAL


def test_pinned_store_and_explicit_recovery(local: Path) -> None:
    assert paths.resolve_data(None) == local
    assert not local.exists()
    pointer = local / "cityquery/store"
    pointer.parent.mkdir(parents=True)
    pointer.write_text("trial-1\n")
    dest = local / "stores/trial-1"
    assert paths.resolve_data(None) == paths.resolve_data(str(dest)) == dest
    assert not dest.exists()
    pointer.write_text("../invalid")
    with pytest.raises(ValueError):
        paths.resolve_data(None)
    assert paths.resolve_data(".local") == local


@pytest.mark.parametrize(
    "value",
    [
        "",
        ".local/../.local",
        ".local/ai/other",
        ".local/phase2e",
        ".local/atlas",
        ".local/backups/one",
        ".local/cityquery/dev",
        ".local/stores",
        ".local/stores/a/b",
        ".local/stores/.hidden",
        "/tmp/other",
    ],
)
def test_reject_conflicting_paths(local: Path, value: str) -> None:
    with pytest.raises(ValueError):
        paths.resolve_data(value)


def test_refuse_storage_links(local: Path, tmp_path: Path) -> None:
    local.mkdir()
    (local / "stores").symlink_to(tmp_path)
    with pytest.raises(ValueError):
        paths.store_path("new")
    (local / "ai").symlink_to(tmp_path)
    with pytest.raises(ValueError):
        paths.resolve_data(None)


def test_isolated_journals(tmp_path: Path) -> None:
    assert ai.LOG.parent == billing.LEDGER.parent == tmp_path


def test_dev_pins_consistent_paths() -> None:
    env = dict(CITYQUERY_DATA_DIR=".local/stores/test", CITYQUERY_DEV="1", PATH=os.defpath)
    subprocess.run(
        [
            sys.executable,
            "-B",
            "-c",
            """
from backend.app.local_paths import LOCAL, DATA
from backend.app.db import edition
from backend.app.ai import billing, housing_catalog
from backend.app.api import ai
from backend.app.services import transit_store
from scripts import transit_history_sources, hpd
assert DATA == LOCAL / "stores/test"
assert edition.ROOT == DATA / "phase2e/311"
assert hpd.ROOT == housing_catalog.ROOT == DATA / "ai/hpd"
assert transit_store.ROOT == DATA / "ai/transit"
assert transit_history_sources.ROOT == DATA / "ai/transit-history"
assert ai.LOG.parent.parent == billing.LEDGER.parent.parent == LOCAL / "cityquery/dev"
""",
        ],
        cwd=paths.PROJECT,
        env=env,
        check=True,
    )
