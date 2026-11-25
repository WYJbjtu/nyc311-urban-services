"""Fail closed before migration/test DDL. Never discover a DB by probing ports."""

import os
import re
import subprocess
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

import sqlalchemy as sa

from backend.app.db.config import database_url

ROOT = Path(__file__).resolve().parents[3]
TEST_DATABASE = re.compile(r"nyc311_m1_test_[0-9a-f]{32}")


def docker(*args: str) -> str:
    return subprocess.run(
        ["docker", *args], cwd=ROOT, check=True, capture_output=True, text=True, timeout=20
    ).stdout.strip()


def project_cluster(port: int) -> str:
    """Verify local Compose ownership before connecting to a published endpoint."""
    if any(
        k.startswith(("COMPOSE_", "PG")) or k in ("DOCKER_CONTEXT", "DOCKER_HOST")
        for k in os.environ
    ):
        raise RuntimeError("Remove Compose, Docker target and libpq overrides before migration")
    endpoint = docker("context", "inspect", "--format", "{{.Endpoints.docker.Host}}")
    if not endpoint.startswith(("unix:///", "npipe:////./pipe/")):
        raise RuntimeError("Migration requires a local Docker engine")
    container = docker("compose", "ps", "-q", "db")
    ownership = docker(
        "inspect",
        "--format",
        '{{index .Config.Labels "com.docker.compose.project"}} '
        '{{index .Config.Labels "com.docker.compose.service"}} '
        '{{range .Mounts}}{{if eq .Destination "/var/lib/postgresql/data"}}{{.Name}}{{end}}{{end}} '
        '{{range (index .NetworkSettings.Ports "5432/tcp")}}{{.HostIp}}:{{.HostPort}} {{end}}',
        container,
    )
    if ownership != f"nyc311-platform db nyc311-platform_pgdata 127.0.0.1:{port}":
        raise RuntimeError("Wrong Compose owner, volume or port; refusing migration")
    return docker(
        "compose",
        "exec",
        "-T",
        "db",
        "psql",
        "-XAt",
        "-U",
        "nyc311_local",
        "-d",
        "nyc311",
        "-c",
        "SELECT system_identifier FROM pg_control_system()",
    )


@contextmanager
def project_connection(database: str = "nyc311") -> Iterator[sa.Connection]:
    if database != "nyc311" and not (
        os.getenv("NYC311_TEST_DB") == "1" and TEST_DATABASE.fullmatch(database)
    ):
        raise ValueError("Not a project migration database")
    url = database_url().set(database=database)
    cluster = project_cluster(url.port)
    engine = sa.create_engine(
        url,
        poolclass=sa.pool.NullPool,
        hide_parameters=True,
        connect_args={"connect_timeout": 5, "options": "-csearch_path=public"},
    )
    try:
        with engine.connect() as connection:
            identity = connection.exec_driver_sql(
                "SELECT current_database(), current_user, system_identifier::text "
                "FROM pg_control_system()"
            ).one()
            if tuple(identity) != (database, "nyc311_local", cluster):
                raise RuntimeError("Published endpoint does not match the project database")
            connection.commit()  # End read-only preflight before Alembic starts its transaction.
            yield connection
    finally:
        engine.dispose()
