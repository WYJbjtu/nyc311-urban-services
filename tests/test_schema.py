"""Schema contracts that don't need a running service or credentials."""

from io import StringIO

import pytest
from alembic import command
from alembic.config import Config

from backend.app.db.migration_target import ROOT, project_connection
from backend.app.db.models import Base


def test_offline_upgrade(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("NYC311_DB_PASSWORD", raising=False)
    output = StringIO()
    command.upgrade(Config(ROOT / "alembic.ini", output_buffer=output), "head", sql=True)
    ddl = output.getvalue()
    assert set(Base.metadata.tables) == {
        "data_sources",
        "agencies",
        "categories",
        "service_requests",
    }
    for name in Base.metadata.tables:
        assert f"CREATE TABLE {name}" in ddl
    assert "geography(POINT,4326)" in ddl
    assert "0001_nyc311_snapshot" in ddl
    assert "DROP " not in ddl


def test_reject_nonproject_db_before_connecting(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("NYC311_TEST_DB", raising=False)
    for name in ("postgres", "nyc311_m1_test_" + "0" * 32):
        with pytest.raises(ValueError, match="Not a project"), project_connection(name):
            pytest.fail("unsafe connection")
