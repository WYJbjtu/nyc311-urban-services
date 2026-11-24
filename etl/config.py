"""Use the same attested local project target as migrations, never a generic DSN."""

from collections.abc import Iterator
from contextlib import contextmanager

from sqlalchemy import Connection
from sqlalchemy.exc import DBAPIError

from backend.app.db.config import database_url
from backend.app.db.migration_target import project_connection


@contextmanager
def batch(c: Connection, capture: str, page: int, phase: str) -> Iterator[None]:
    """Commit one stage or leave just a sanitized, independently durable failure event."""
    try:
        with c.begin():
            yield
    except Exception:
        with c.begin():
            c.exec_driver_sql(
                "INSERT INTO etl_v2.failures(capture,page,phase) VALUES (%s,%s,%s)",
                (capture, page, phase),
            )
        raise RuntimeError(f"{phase} page rolled back") from None


@contextmanager
def target() -> Iterator[Connection]:
    if database_url().port != 15439:
        raise RuntimeError("unexpected project publication")
    with project_connection() as c:
        if (
            c.exec_driver_sql("SELECT version_num FROM public.alembic_version").scalar_one()
            != "0001_nyc311_snapshot"
        ):
            raise RuntimeError("unexpected schema")
        versions = c.exec_driver_sql(
            "SELECT current_setting('server_version_num')::int / 10000, postgis_lib_version()"
        ).one()
        if versions[0] != 16 or not versions[1].startswith("3.7."):
            raise RuntimeError("unexpected project runtime")
        c.exec_driver_sql("SET TIME ZONE 'UTC'")
        c.exec_driver_sql("SET lock_timeout='5s'")
        c.exec_driver_sql("SET statement_timeout='30s'")
        c.commit()
        try:
            yield c
        except DBAPIError:
            # A failing constraint/COPY may include source values in driver context.
            raise RuntimeError("verified project database operation failed") from None
