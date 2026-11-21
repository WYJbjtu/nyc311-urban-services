"""Create the NYC 311 snapshot schema; PostGIS is an existing prerequisite."""

import sqlalchemy as sa
from alembic import op
from geoalchemy2 import Geography

revision = "0001_nyc311_snapshot"
down_revision = None
branch_labels = None
depends_on = None


def nonblank(column: str) -> sa.CheckConstraint:
    return sa.CheckConstraint(f"{column} ~ '[^[:space:]]'", name=f"ck_{column}_nonblank")


def upgrade() -> None:
    key = sa.Text(collation="C")
    sources = op.create_table(
        "data_sources",
        sa.Column("source_id", sa.Integer, sa.Identity(always=True), primary_key=True),
        sa.Column("source_key", key, nullable=False),
        sa.Column("dataset_url", sa.Text, nullable=False),
        sa.UniqueConstraint("source_key", name="uq_sources_key"),
        nonblank("source_key"),
        nonblank("dataset_url"),
    )
    op.create_table(
        "agencies",
        sa.Column(
            "source_id", sa.Integer, sa.ForeignKey("data_sources.source_id"), primary_key=True
        ),
        sa.Column("agency_code", key, primary_key=True),
        sa.Column("display_name", sa.Text),
        nonblank("agency_code"),
        nonblank("display_name"),
    )
    op.create_table(
        "categories",
        sa.Column("category_id", sa.Integer, sa.Identity(always=True), primary_key=True),
        sa.Column("category_label", key, nullable=False),
        sa.UniqueConstraint("category_label", name="uq_categories_label"),
        nonblank("category_label"),
    )
    op.create_table(
        "service_requests",
        sa.Column("request_id", sa.BigInteger, sa.Identity(always=True), primary_key=True),
        sa.Column("source_id", sa.Integer, sa.ForeignKey("data_sources.source_id"), nullable=False),
        sa.Column("external_request_id", key, nullable=False),
        sa.Column("agency_code", key),
        sa.Column("reported_agency_name", sa.Text),
        sa.Column("category_id", sa.Integer, sa.ForeignKey("categories.category_id")),
        sa.Column("category_detail", sa.Text),
        sa.Column("status", sa.Text),
        sa.Column("created_at", sa.DateTime(timezone=False)),
        sa.Column("closed_at", sa.DateTime(timezone=False)),
        sa.Column("resolution_action_updated_at", sa.DateTime(timezone=False)),
        sa.Column("administrative_area", sa.Text),
        sa.Column("community_board", sa.Text),
        sa.Column("postal_code", sa.Text),
        sa.Column("submission_channel", sa.Text),
        sa.Column("position", Geography("POINT", 4326, spatial_index=False)),
        sa.Column("source_row_updated_at", sa.DateTime(timezone=True)),
        sa.Column("source_observed_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column(
            "ingested_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
        ),
        sa.Column("mapping_version", sa.Text, nullable=False),
        sa.UniqueConstraint("source_id", "external_request_id", name="uq_requests_source_external"),
        sa.ForeignKeyConstraint(
            ["source_id", "agency_code"],
            ["agencies.source_id", "agencies.agency_code"],
            name="fk_requests_reported_agency",
        ),
        nonblank("external_request_id"),
        nonblank("reported_agency_name"),
        nonblank("mapping_version"),
    )
    op.create_index(
        "ix_requests_created_page",
        "service_requests",
        [sa.text("created_at DESC"), sa.text("request_id DESC")],
    )
    op.create_index(
        "ix_requests_position",
        "service_requests",
        ["position"],
        postgresql_using="gist",
        postgresql_where=sa.text("position IS NOT NULL"),
    )
    op.bulk_insert(
        sources,
        [
            {
                "source_key": "nyc-open-data:erm2-nwe9",
                "dataset_url": "https://data.cityofnewyork.us/d/erm2-nwe9",
            }
        ],
    )


def downgrade() -> None:
    # This revision has no data-preserving inverse. Only exercise it in test databases.
    op.execute("""DO $$ BEGIN
        IF current_database() !~ '^nyc311_m1_test_[0-9a-f]{32}$' THEN
            RAISE EXCEPTION 'Refusing destructive downgrade outside a disposable project test DB';
        END IF;
    END $$""")
    for table in ("service_requests", "categories", "agencies", "data_sources"):
        op.drop_table(table)
