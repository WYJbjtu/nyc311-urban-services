"""SQLAlchemy pool for immutable local analytical files, isolated from PostgreSQL."""

import re
from collections.abc import Iterator
from contextlib import contextmanager, suppress
from pathlib import Path
from threading import Lock, Timer
from time import monotonic
from typing import Any

import duckdb
import sqlalchemy as sa
from sqlalchemy.engine.default import DefaultDialect

from backend.app.db import edition

TIMEOUT = 12.0
CONFIG = {
    "threads": 4,
    "memory_limit": "3GB",
    "enable_external_access": False,
    "autoinstall_known_extensions": False,
    "autoload_known_extensions": False,
    "allow_community_extensions": False,
    "lock_configuration": True,
}
# The shared query templates use psycopg markers. Only markers are adapted,
# never interpolating a value, SQL identifier or expression from a caller.
MARKER = re.compile(r"%(?:\(([a-zA-Z_]\w*)\))?s")


def bind(statement: str, params: Any) -> tuple[str, tuple]:
    if isinstance(params, dict):
        params = tuple(params[m[1]] for m in MARKER.finditer(statement))
    return MARKER.sub("?", statement), tuple(params)


class Handle:
    """One active DB-API cursor per checkout. Autocommit reads of one frozen file."""

    def __init__(self, path: Path) -> None:
        self.db = duckdb.connect(str(path), read_only=True, config=CONFIG)
        self.lock = Lock()
        self.active = None

    def cursor(self) -> duckdb.DuckDBPyConnection:
        with self.lock:
            self.active = self.db.cursor()
            return self.active

    def cancel(self) -> None:
        with self.lock, suppress(duckdb.Error):
            if self.active is not None:
                self.active.interrupt()

    def commit(self) -> None:
        # DuckDB cursors run standalone read transactions on the same immutable snapshot.
        with self.lock:
            self.active = None

    rollback = commit

    def close(self) -> None:
        self.db.close()


def pool() -> sa.Engine:
    path, meta = edition.accepted()
    expected = edition.attest(path, meta)
    dialect = DefaultDialect(dbapi=duckdb, paramstyle="qmark")
    queue = sa.pool.QueuePool(
        lambda: Handle(path), pool_size=4, max_overflow=0, timeout=3, dialect=dialect
    )
    engine = sa.Engine(queue, dialect, sa.URL.create("duckdb"), hide_parameters=True)

    @sa.event.listens_for(engine, "before_cursor_execute", retval=True)
    def prepare(
        conn: sa.Connection,
        cursor: Any,
        statement: str,
        parameters: Any,
        context: Any,
        executemany: bool,
    ) -> tuple[str, tuple]:
        if monotonic() >= conn.info.get("research_deadline", float("inf")):
            from backend.app.db.reader import QueryTimeout

            raise QueryTimeout
        return bind(statement, parameters)

    @sa.event.listens_for(queue, "checkout")
    def checkout(dbapi: Handle, record: Any, proxy: Any) -> None:
        from backend.app.db.reader import SchemaUnavailable

        try:
            if edition.stamp(path) != expected:
                raise SchemaUnavailable
        except (ValueError, OSError):
            raise SchemaUnavailable from None

    return engine


@contextmanager
def snapshot(engine: sa.Engine) -> Iterator[sa.Connection]:
    from backend.app.db.reader import QueryTimeout, SchemaUnavailable

    _, meta = edition.accepted()
    with engine.begin() as c:
        handle = c.connection.driver_connection
        c.info["research_deadline"] = monotonic() + TIMEOUT
        timer = Timer(TIMEOUT, handle.cancel)
        timer.daemon = True
        timer.start()
        try:
            identity = c.exec_driver_sql("""SELECT current_setting('access_mode'),
                current_setting('enable_external_access'), edition, population
                FROM research_edition""").one()
            if tuple(identity) != ("read_only", False, meta["edition"], meta["count"]):
                raise SchemaUnavailable
            c.info["research"] = meta
            yield c
        except sa.exc.DBAPIError as exc:
            if isinstance(exc.orig, duckdb.InterruptException):
                raise QueryTimeout from None
            raise
        finally:
            timer.cancel()
            timer.join()
            c.info.pop("research_deadline", None)
