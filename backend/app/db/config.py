"""Explicit project endpoints; never inherit a generic DATABASE_URL or PGHOST."""

import os

from sqlalchemy import URL


def database_url(*, in_compose: bool = False) -> URL:
    """Build, but do not open, the local dev connection. Load .env at the caller."""
    return URL.create(
        "postgresql+psycopg",
        username="nyc311_local",
        password=os.environ["NYC311_DB_PASSWORD"],
        host="db" if in_compose else "127.0.0.1",
        port=5432 if in_compose else int(os.getenv("NYC311_DB_PORT") or "15439"),
        database="nyc311",
    )
