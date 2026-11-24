"""HTTP validation and failure behavior: offline, including with .env loaded."""

from typing import Any

import httpx
import psycopg
import pytest

from backend.app.db import reader
from backend.app.main import app

pytestmark = pytest.mark.anyio
WINDOW = "start=2025-01-01&end=2025-02-01"


@pytest.mark.parametrize(
    "path",
    [
        "requests",
        "requests?start=2025-02-01&end=2025-02-01",
        "requests?start=2025-02-01&end=2025-01-01",
        "requests?start=2025-02-30&end=2025-03-01",
        "requests?start=2025-01-01T00:00Z&end=2025-02-01",
        "analytics/agency-category?start=2020-01-01&end=2025-02-01",
        "analytics/monthly-volume?start=1735689600&end=2025-02-01",
        f"requests?{WINDOW}&limit=101",
        f"requests?{WINDOW}&limit=0",
        f"requests?{WINDOW}&status=%20",
        f"requests?{WINDOW}&agency_code=%00",
        f"requests?{WINDOW}&last_time=2025-01-01",
        f"requests?{WINDOW}&last_id=1",
        f"requests?{WINDOW}&limit=1&limit=2",
        f"requests?{WINDOW}&cursor=not-valid",
        f"requests?{WINDOW}&cursor=",
        "requests/9223372036854775808",
        "requests/-1",
        "dataset?unexpected=true",
        "categories?limit=101",
        f"analytics/closure-duration?{WINDOW}&borough=Q",
    ],
)
async def test_invalid_parameters(api: httpx.AsyncClient, path: str) -> None:
    assert (await api.get(path)).status_code == 422


async def test_missing_config_does_not_hide_liveness(api: httpx.AsyncClient) -> None:
    assert (await api.get("http://test/health")).json() == {"status": "ok"}
    response = await api.get("ready")
    assert response.status_code == 503
    assert response.json() == {
        "database": "unavailable",
        "schema_state": "unknown",
        "dataset": "unknown",
    }
    assert (await api.get("dataset")).status_code == 503


async def test_refused_connection_is_sanitized(
    api: httpx.AsyncClient, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    def refused(**kwargs: Any) -> None:
        raise psycopg.OperationalError("synthetic-secret-in-driver-message")

    monkeypatch.setenv("NYC311_DB_PASSWORD", "offline-test")
    monkeypatch.setenv("NYC311_DB_PORT", "15439")
    monkeypatch.setattr(reader, "project_cluster", lambda _: "offline")
    monkeypatch.setattr(psycopg, "connect", refused)
    pool = reader.create_pool()
    try:
        monkeypatch.setattr(app.state, "reader", reader.Reader(pool))
        response = await api.get("dataset")
        assert response.status_code == 503 and response.json() == {"detail": "database_unavailable"}
        assert (await api.get("ready")).status_code == 503
        assert "synthetic-secret" not in caplog.text
    finally:
        pool.dispose()


async def test_wrong_port_refused_before_connecting(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("NYC311_DB_PASSWORD", "offline-test")
    monkeypatch.setenv("NYC311_DB_PORT", "5432")
    with pytest.raises(ValueError, match="approved local endpoint"):
        reader.create_pool()
