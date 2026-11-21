import pytest

from backend.app.db.config import database_url


def test_project_endpoints(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("NYC311_DB_PASSWORD", "unit-test-only")
    monkeypatch.delenv("NYC311_DB_PORT", raising=False)
    monkeypatch.setenv("DATABASE_URL", "ignored")
    local = database_url()
    assert (local.host, local.port, local.database) == ("127.0.0.1", 15439, "nyc311")
    monkeypatch.setenv("NYC311_DB_PORT", "25439")
    assert database_url().port == 25439
    network = database_url(in_compose=True)
    assert (network.host, network.port, network.database) == ("db", 5432, "nyc311")
