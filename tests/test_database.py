"""Explicit opt-in; never probe an arbitrary host port or DATABASE_URL."""

import os
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
COMPOSE = ["docker", "compose", "-f", "compose.yaml", "-p", "nyc311-platform"]


@pytest.mark.integration
@pytest.mark.skipif(os.getenv("NYC311_TEST_DB") != "1", reason="requires project Compose db")
def test_database_versions() -> None:
    query = (
        "SELECT current_database(), current_setting('server_version_num')::int / 10000, "
        "postgis_lib_version()"
    )
    psql = ["psql", "-XAt", "-v", "ON_ERROR_STOP=1", "-U", "nyc311_local", "-d", "nyc311"]
    result = subprocess.run(
        [*COMPOSE, "exec", "-T", "db", *psql, "-c", query],
        cwd=ROOT,
        check=True,
        capture_output=True,
        text=True,
        timeout=20,
    )
    database, pg_major, postgis = result.stdout.strip().split("|")
    assert (database, pg_major) == ("nyc311", "16")
    assert postgis.startswith("3.7.")
