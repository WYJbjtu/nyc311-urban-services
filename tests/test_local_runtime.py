"""Exercise the local supervisor with private files, simulated processes and no network."""

from pathlib import Path
from unittest.mock import MagicMock, Mock

import pytest

from backend.app import production
from scripts import cityquery
from scripts import local_runtime as runtime


@pytest.fixture(autouse=True)
def sandbox(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    control = tmp_path / "control"
    control.mkdir()
    state = tmp_path / "server"
    state.mkdir()
    monkeypatch.setattr(runtime, "ROOT", tmp_path)
    monkeypatch.setattr(runtime, "FRONT", tmp_path / "frontend")
    monkeypatch.setattr(runtime, "CONTROL", control)
    monkeypatch.setattr(runtime, "STATE", state)
    monkeypatch.setattr(runtime, "RECORD", control / "instance.json")
    monkeypatch.setattr(runtime, "LOG", control / "logs/local.log")
    monkeypatch.setattr(production, "DIST", runtime.FRONT / "dist")
    monkeypatch.setattr(runtime, "subprocess", Mock())
    monkeypatch.setattr(runtime, "time", Mock())
    monkeypatch.setattr(runtime, "socket", MagicMock())
    monkeypatch.setattr(runtime, "get", Mock(side_effect=AssertionError("Unexpected HTTP")))
    monkeypatch.setattr(cityquery, "stop", Mock())
    monkeypatch.setenv("DEEPSEEK_API_KEY", "private-model-secret")
    monkeypatch.setenv("NYC311_DB_PASSWORD", "private-database-secret")


def test_owner_requires_start_time_checkout_and_exact_command(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    proc = tmp_path / "proc/765"
    proc.mkdir(parents=True)
    monkeypatch.setattr(runtime, "Path", lambda name: tmp_path / name.lstrip("/"))
    (proc / "cwd").symlink_to(tmp_path)
    (proc / "cmdline").write_bytes(b"python\0-B\0-m\0scripts.local_ops\0serve\0")
    # Field 22 is starttime. The command in parentheses can itself include closing parens.
    (proc / "stat").write_text("765 (local) worker) S " + "0 " * 18 + "1263 0")
    record = {"pid": 765, "ticks": "1263"}
    runtime.write(runtime.RECORD, record)
    assert runtime.owner() == record
    runtime.write(runtime.RECORD, dict(record, ticks="1262"))
    assert runtime.owner() is None
    runtime.write(runtime.RECORD, record)
    (proc / "cwd").unlink()
    (proc / "cwd").symlink_to(tmp_path / "other")
    assert runtime.owner() is None
    (proc / "cwd").unlink()
    (proc / "cwd").symlink_to(tmp_path)
    (proc / "cmdline").write_bytes(b"python\0-m\0scripts.local_ops\0serve-other\0")
    assert runtime.owner() is None
    runtime.RECORD.write_text("{")
    assert runtime.owner() is None


def test_unmanaged_listener_with_stale_stop_token_is_untouched() -> None:
    (runtime.STATE / "active").write_text("a" * 32)
    listener = runtime.socket.socket.return_value.__enter__.return_value
    listener.bind.side_effect = OSError("occupied")
    with pytest.raises(runtime.Problem, match="Unmanaged"):
        runtime.shutdown()
    listener.bind.assert_called_once_with(("127.0.0.1", runtime.PORT))
    cityquery.stop.assert_not_called()


def test_shutdown_requires_token_and_waits_for_port_release(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(runtime, "owner", Mock(return_value={"pid": 765}))
    with pytest.raises(runtime.Problem, match="token"):
        runtime.shutdown()
    cityquery.stop.assert_not_called()
    (runtime.STATE / "active").write_text("a" * 32)
    runtime.owner.side_effect = [{"pid": 765}, None, None, None]
    monkeypatch.setattr(runtime, "port_free", Mock(side_effect=[False, True, True]))
    runtime.shutdown()
    runtime.shutdown()
    cityquery.stop.assert_called_once_with(runtime.STATE)
    runtime.time.sleep.assert_called_once()


def test_healthy_process_needs_ui_database_and_agent() -> None:
    replies = {
        "/health": {"status": "ok"},
        "/": {"html": True},
        "/api/v1/ready": {"database": "unreachable"},
        "/api/v1/dataset": {"coverage": {"version": "v1"}, "accepted_count": 45},
        "/api/v1/ai/capabilities": {
            "configured": False,
            "provider": "deepseek",
            "resource_policy": "observe",
            "model": "example",
        },
    }
    runtime.get.side_effect = replies.__getitem__
    assert "error" in runtime.health()
    replies["/api/v1/ready"] = {
        "database": "reachable",
        "schema_state": "available",
        "dataset": "loaded",
    }
    assert "error" in runtime.health()
    replies["/api/v1/ai/capabilities"]["configured"] = True
    assert runtime.health() == {"edition": "v1", "count": 45, "model": "example"}
    replies["/"]["html"] = False
    assert "error" in runtime.health()
    runtime.get.side_effect = TimeoutError("private detail")
    assert "private detail" not in runtime.health()["error"]


@pytest.mark.parametrize("response", [{"error": "not ready"}, {"edition": "wrong"}])
def test_failed_start_reaps_only_its_own_child(
    monkeypatch: pytest.MonkeyPatch, response: dict
) -> None:
    (runtime.STATE / "active").write_text("a" * 32)
    child = runtime.subprocess.Popen.return_value
    child.pid = 765
    child.poll.return_value = None
    runtime.time.monotonic.side_effect = [0, 1, 100]
    monkeypatch.setattr(runtime, "ticks", lambda pid: "1263")
    monkeypatch.setattr(runtime, "owner", lambda: {"pid": child.pid})
    monkeypatch.setattr(runtime, "health", Mock(return_value=response))
    with pytest.raises(runtime.Problem):
        runtime.launch({"edition": "v1", "data": str(runtime.ROOT), "count": 45})
    runtime.health.assert_called_once()
    child.terminate.assert_called_once_with()
    child.wait.assert_called_once()
    cityquery.stop.assert_not_called()
    assert "private-model-secret" not in runtime.RECORD.read_text()


def test_missing_key_and_endpoint_override_are_rejected(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("DEEPSEEK_API_KEY")
    with pytest.raises(runtime.Problem, match="DEEPSEEK_API_KEY"):
        runtime.environment()
    monkeypatch.setenv("DEEPSEEK_API_KEY", "private-model-secret")
    monkeypatch.setenv("CITYQUERY_AI_URL", "private-endpoint")
    with pytest.raises(runtime.Problem) as caught:
        runtime.environment()
    assert "private-" not in str(caught.value)


def test_content_changes_invalidate_build_without_forwarding_secrets(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    source = runtime.FRONT / "src/App.tsx"
    source.parent.mkdir(parents=True)
    source.write_text("version one")
    dist = production.DIST
    dist.mkdir()
    output = dist / "index.html"
    monkeypatch.setattr(
        production, "public_bundle", lambda folder: (folder / "index.html").read_bytes()
    )
    build = runtime.subprocess.run
    build.side_effect = lambda *args, **kwargs: output.write_bytes(source.read_bytes())
    first = runtime.bundle()
    source.touch()
    assert runtime.bundle() == first and build.call_count == 1
    source.write_text("version two")
    second = runtime.bundle()
    assert first != second and build.call_count == 2
    output.write_text("corrupted")
    assert runtime.bundle() == second and build.call_count == 3
    output.unlink()
    assert runtime.bundle() == second and build.call_count == 4
    for call in build.call_args_list:
        env = call.kwargs["env"]
        assert env["CITYQUERY_RESEARCH"] == "1"
        assert "DEEPSEEK_API_KEY" not in env and "NYC311_DB_PASSWORD" not in env
    source.write_text("broken")
    build.side_effect = RuntimeError("private-command-output")
    with pytest.raises(runtime.Problem) as caught:
        runtime.bundle()
    assert "private-" not in str(caught.value)
    assert "private-" not in runtime.LOG.read_text()


def test_log_rotation_is_bounded_and_rejects_links(tmp_path: Path) -> None:
    for i in range(6):
        runtime.event(f"entry {i} " + "x" * 300_000)
    logs = sorted(runtime.LOG.parent.glob("local.log*"))
    assert len(logs) == 4
    for i, path in enumerate(logs):
        assert path.stat().st_size <= 512 * 1024
        assert f"entry {5 - i} " in path.read_text()
    protected = tmp_path / "protected"
    protected.write_text("untouched")
    runtime.LOG.unlink()
    runtime.LOG.symlink_to(protected)
    with pytest.raises(runtime.Problem):
        runtime.event("new message")
    assert protected.read_text() == "untouched"
