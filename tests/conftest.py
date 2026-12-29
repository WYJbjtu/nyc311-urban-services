import os
from collections.abc import AsyncIterator, Iterator
from pathlib import Path
from uuid import uuid4

import httpx
import pytest

from backend.app.db.migration_target import project_connection
from backend.app.main import app


@pytest.fixture
def scratch_db() -> Iterator[str]:
    if os.getenv("NYC311_TEST_DB") != "1":
        pytest.skip("requires project Compose db")
    name = "nyc311_m1_test_" + uuid4().hex
    with project_connection() as admin:
        admin.execution_options(isolation_level="AUTOCOMMIT")
        # Never adopt (or later drop) an existing DB; never force a disconnect.
        admin.exec_driver_sql(f'CREATE DATABASE "{name}" TEMPLATE template0')
        try:
            with project_connection(name) as conn, conn.begin():
                conn.exec_driver_sql("CREATE EXTENSION postgis")
            yield name
        finally:
            admin.exec_driver_sql(f'DROP DATABASE "{name}"')


@pytest.fixture
def api_target(monkeypatch: pytest.MonkeyPatch) -> None:
    """Offline by default, even if the developer ran pytest with .env loaded."""
    monkeypatch.delenv("NYC311_DB_PASSWORD", raising=False)


@pytest.fixture
async def api(api_target: None) -> AsyncIterator[httpx.AsyncClient]:
    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://test/api/v1/"
        ) as client,
    ):
        yield client


@pytest.fixture(autouse=True)
def private_ai_journals(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """Test doubles and failed requests must never append to a real ledger."""
    from backend.app.ai import billing
    from backend.app.api import ai

    monkeypatch.setattr(billing, "LEDGER", tmp_path / "usage-v2.jsonl")
    monkeypatch.setattr(ai, "LOG", tmp_path / "runs.jsonl")
