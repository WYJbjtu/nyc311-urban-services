"""Local-only read pool. No engine, connection or Docker probe on import."""

from collections.abc import Iterator
from contextlib import contextmanager
from subprocess import SubprocessError

import psycopg
import sqlalchemy as sa

from backend.app.db import edition
from backend.app.db.config import database_url
from backend.app.db.migration_target import project_cluster

SOURCE = "nyc-open-data:erm2-nwe9"
REVISION = "0001_nyc311_snapshot"


class DatabaseUnavailable(Exception):
    """No verified connection, pool exhausted or read timed out."""


class QueryTimeout(DatabaseUnavailable):
    """The active reader interrupted a query at the fixed deadline."""


class SchemaUnavailable(Exception):
    """Database reached, but not the reviewed single-feed snapshot schema."""


def create_pool() -> sa.Engine:
    if edition.research():
        from backend.app.db.research import pool

        return pool()
    url = database_url()
    if url.port != 15439 or not url.password:
        raise ValueError("The API requires the approved local endpoint")

    def connect() -> psycopg.Connection:
        try:
            cluster = project_cluster(15439)
        except (RuntimeError, OSError, SubprocessError):
            raise DatabaseUnavailable from None
        db = psycopg.connect(
            host=url.host,
            port=url.port,
            user=url.username,
            password=url.password,
            dbname=url.database,
            application_name="nyc311-api",
            connect_timeout=3,
            options="-cdefault_transaction_read_only=on -cstatement_timeout=5000 "
            "-csearch_path=pg_catalog,public -ctimezone=UTC",
        )
        try:
            identity = db.execute(
                "SELECT current_database(), current_user, system_identifier::text "
                "FROM pg_control_system()"
            ).fetchone()
            if identity != (url.database, url.username, cluster):
                raise DatabaseUnavailable
            db.rollback()
            return db
        except BaseException:
            db.close()
            raise

    return sa.create_engine(
        url,
        creator=connect,
        pool_size=4,
        max_overflow=0,
        pool_timeout=2,
        pool_pre_ping=True,
        isolation_level="REPEATABLE READ",
        hide_parameters=True,
    )


class Reader:
    def __init__(self, engine: sa.Engine | None) -> None:
        self.engine = engine

    @contextmanager
    def snapshot(self) -> Iterator[sa.Connection]:
        if self.engine is None:
            raise DatabaseUnavailable
        try:
            if self.engine.url.drivername == "duckdb":
                from backend.app.db.research import snapshot

                with snapshot(self.engine) as conn:
                    yield conn
                return
            if edition.research():
                raise DatabaseUnavailable  # No academic fallback in the research profile.
            with self.engine.begin() as conn:
                # Parameter selectivity varies by months and reported region. Re-plan
                # prepared reads with their actual values (no forced access method).
                conn.exec_driver_sql("SET LOCAL plan_cache_mode='force_custom_plan'")
                # Fail closed on missing revision, relations, or additional feeds: the
                # six shared contracts deliberately query a single NYC snapshot.
                schema_ok = conn.exec_driver_sql(
                    "SELECT (SELECT version_num FROM public.alembic_version) = %(rev)s "
                    "AND (SELECT count(*) = 1 AND bool_and(source_key = %(src)s) "
                    "FROM public.data_sources) AND to_regclass('public.agencies') IS NOT NULL "
                    "AND to_regclass('public.categories') IS NOT NULL "
                    "AND to_regclass('public.service_requests') IS NOT NULL",
                    {"rev": REVISION, "src": SOURCE},
                ).scalar_one()
                if not schema_ok:
                    raise SchemaUnavailable
                yield conn
        except sa.exc.DBAPIError as exc:
            if getattr(exc.orig, "sqlstate", None) == "57014":
                raise QueryTimeout from None
            if getattr(exc.orig, "sqlstate", None) in {"42P01", "42703", "21000"}:
                raise SchemaUnavailable from None
            raise DatabaseUnavailable from None
        except sa.exc.TimeoutError:
            raise DatabaseUnavailable from None
