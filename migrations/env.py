"""Alembic entry point. No runtime app startup migrations or generic DB URL."""

from alembic import context

from backend.app.db.migration_target import project_connection
from backend.app.db.models import Base


def include_name(name: str | None, type_: str, parent_names: dict[str, str | None]) -> bool:
    # Don't propose drops for PostGIS-owned tables, e.g. public.spatial_ref_sys.
    return type_ != "table" or name in Base.metadata.tables


if context.is_offline_mode():
    context.configure(dialect_name="postgresql", literal_binds=True, target_metadata=Base.metadata)
    with context.begin_transaction():
        context.run_migrations()
else:
    with project_connection(context.config.attributes.get("test_database", "nyc311")) as conn:
        context.configure(connection=conn, target_metadata=Base.metadata, include_name=include_name)
        with context.begin_transaction():
            context.run_migrations()
