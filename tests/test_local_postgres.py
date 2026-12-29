"""Offline tests. No actual Docker calls, sockets, or PostgreSQL DDL."""

import io
import json
import os
import tarfile
from pathlib import Path
from unittest.mock import Mock

import pytest

from scripts import local_postgres as pg

CID = "5" * 64
PORTS = json.dumps(pg.BINDINGS, separators=(",", ":"))
SPEC = (
    "running healthy postgis/postgis:16-3.7-alpine nyc311-platform_default "
    f"volume nyc311-platform_pgdata {pg.DATA} {PORTS} {PORTS}"
)


@pytest.fixture(autouse=True)
def docker(monkeypatch: pytest.MonkeyPatch) -> Mock:
    for k in tuple(os.environ):
        if k.startswith(("PG", "COMPOSE_", "DOCKER_")):
            monkeypatch.delenv(k)
    cli = Mock()
    monkeypatch.setattr(pg, "_docker", cli)
    return cli


@pytest.mark.parametrize(
    ("good", "replacement"),
    [
        ("15439", "5433"),
        ("127.0.0.1", "0.0.0.0"),
        (pg.VOLUME, "other_volume"),
        ("postgis/postgis:16-3.7-alpine", "unexpected_image"),
    ],
)
def test_ownership_checks_before_start(docker: Mock, good: str, replacement: str) -> None:
    bad = SPEC.replace(good, replacement)
    docker.side_effect = [
        b"unix:///var/run/docker.sock",
        CID.encode(),
        b"nyc311-platform pgdata local 0",
        bad.encode(),
    ]
    with pytest.raises(RuntimeError, match="Unexpected image"):
        pg.start()


def test_missing_owner_never_creates_database(docker: Mock) -> None:
    docker.side_effect = [b"unix:///var/run/docker.sock", b""]
    with pytest.raises(RuntimeError, match="existing"):
        pg.start()


def test_refuse_compose_override(monkeypatch: pytest.MonkeyPatch, docker: Mock) -> None:
    monkeypatch.setenv("COMPOSE_PROJECT_NAME", "other")
    with pytest.raises(RuntimeError, match="overrides"):
        pg.stop()
    docker.assert_not_called()


def test_refuse_uninitialized_volume(monkeypatch: pytest.MonkeyPatch, docker: Mock) -> None:
    monkeypatch.setattr(pg, "_owner", lambda: (CID, "exited", "unhealthy"))
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w"):
        pass
    docker.return_value = buf.getvalue()
    with pytest.raises(RuntimeError, match="PG_VERSION"):
        pg.start()
    docker.assert_called_once_with("cp", f"{CID}:{pg.DATA}/PG_VERSION", "-")


def test_ready_wait_and_timeout(monkeypatch: pytest.MonkeyPatch, docker: Mock) -> None:
    starting = CID, "running", "starting"
    monkeypatch.setattr(pg.time, "sleep", lambda _: None)
    monkeypatch.setattr(pg, "_owner", lambda: starting)
    with pytest.raises(RuntimeError, match="timed out"):
        pg.start()
    monkeypatch.setattr(
        pg, "_owner", Mock(side_effect=[starting, starting, (CID, "running", "healthy")])
    )
    monkeypatch.setattr(pg, "_status", lambda _: {"valid": True})
    assert pg.start()["valid"]
    docker.assert_not_called()


def test_refuse_stop_with_other_clients(monkeypatch: pytest.MonkeyPatch, docker: Mock) -> None:
    monkeypatch.setattr(pg, "_owner", lambda: (CID, "running", "healthy"))
    monkeypatch.setattr(pg, "_status", lambda _: {"valid": True})
    monkeypatch.setattr(pg, "_sql", lambda *_: "1")
    with pytest.raises(RuntimeError, match="clients"):
        pg.stop()
    docker.assert_not_called()


@pytest.mark.parametrize("valid", [False, True])
def test_restore_never_targets_existing_database(
    monkeypatch: pytest.MonkeyPatch, docker: Mock, tmp_path: Path, valid: bool
) -> None:
    backup = tmp_path / "synthetic.dump"
    backup.write_bytes(b"dummy")
    monkeypatch.setattr(pg, "_ready", lambda: CID)
    monkeypatch.setattr(pg, "_status", lambda _: {"bytes": 100})
    monkeypatch.setattr(pg, "_snapshot", lambda *_: {"valid": valid})
    create = Mock()
    monkeypatch.setattr(pg, "_sql", create)
    docker.side_effect = [b"/dev/sde 50000 5000 45000 10% /data", b"", b""]
    if valid:
        name = pg.restore(backup, {"valid": True})
    else:
        with pytest.raises(RuntimeError, match="validation failed") as error:
            pg.restore(backup, {"valid": True})
        name = str(error.value).split()[-1].removesuffix(".")
    assert pg.TEST_DATABASE.fullmatch(name)
    create.assert_called_once_with(CID, f'CREATE DATABASE "{name}" TEMPLATE template0', read=False)
    args = docker.call_args.args
    assert args[args.index("-d") + 1] == name
    assert "--single-transaction" in args and "--clean" not in args and "--create" not in args
