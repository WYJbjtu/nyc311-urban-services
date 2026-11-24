"""Project-local database settings for the NYC 311 ETL.

The loader deliberately reads only the project's own ``NYC311_DB_*`` values.
Generic ``DATABASE_URL``, ``PGHOST`` or ``POSTGRES_*`` variables are ignored so a
run can never silently target another database (see AGENTS.md).
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from urllib.parse import quote

DEFAULT_HOST = "127.0.0.1"
DEFAULT_PORT = 15439
DATABASE = "nyc311"
USER = "nyc311_local"
COMPOSE_HOST = "db"
COMPOSE_PORT = 5432


@dataclass(frozen=True)
class DatabaseSettings:
    """Resolved project database endpoint."""

    host: str
    port: int
    database: str
    user: str
    password: str

    @property
    def dsn(self) -> str:
        """libpq connection string for psycopg."""
        return (
            f"postgresql://{self.user}:{quote(self.password, safe='')}"
            f"@{self.host}:{self.port}/{self.database}"
        )


def load_settings(*, in_compose: bool = False) -> DatabaseSettings:
    """Build settings from the environment without opening a connection."""
    password = os.environ.get("NYC311_DB_PASSWORD")
    if not password:
        raise RuntimeError(
            "NYC311_DB_PASSWORD is not set. Create .env with scripts/init_env.py and pass "
            "--env-file .env, or export the variable in this shell."
        )
    port = COMPOSE_PORT if in_compose else int(os.environ.get("NYC311_DB_PORT") or DEFAULT_PORT)
    return DatabaseSettings(
        host=COMPOSE_HOST if in_compose else DEFAULT_HOST,
        port=port,
        database=DATABASE,
        user=USER,
        password=password,
    )
