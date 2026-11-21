"""NYC-only snapshot schema. Importing metadata does not connect or create tables."""

from datetime import datetime

import sqlalchemy as sa
from geoalchemy2 import Geography, WKBElement
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column


class Base(DeclarativeBase):
    pass


# Exact source identifiers/labels, independent of the cluster's default collation.
KEY_TEXT = sa.Text(collation="C")


def nonblank(column: str) -> sa.CheckConstraint:
    return sa.CheckConstraint(f"{column} ~ '[^[:space:]]'", name=f"ck_{column}_nonblank")


class DataSource(Base):
    __tablename__ = "data_sources"
    __table_args__ = (
        sa.UniqueConstraint("source_key", name="uq_sources_key"),
        nonblank("source_key"),
        nonblank("dataset_url"),
    )

    source_id: Mapped[int] = mapped_column(sa.Identity(always=True), primary_key=True)
    source_key: Mapped[str] = mapped_column(KEY_TEXT)
    dataset_url: Mapped[str] = mapped_column(sa.Text)


class Agency(Base):
    __tablename__ = "agencies"
    __table_args__ = (nonblank("agency_code"), nonblank("display_name"))

    source_id: Mapped[int] = mapped_column(
        sa.ForeignKey("data_sources.source_id"), primary_key=True
    )
    agency_code: Mapped[str] = mapped_column(KEY_TEXT, primary_key=True)
    # Reviewed display label only; never assign last-seen office names to the whole code.
    display_name: Mapped[str | None] = mapped_column(sa.Text)


class Category(Base):
    __tablename__ = "categories"
    __table_args__ = (
        sa.UniqueConstraint("category_label", name="uq_categories_label"),
        nonblank("category_label"),
    )

    category_id: Mapped[int] = mapped_column(sa.Identity(always=True), primary_key=True)
    category_label: Mapped[str] = mapped_column(KEY_TEXT)


class ServiceRequest(Base):
    __tablename__ = "service_requests"
    __table_args__ = (
        sa.UniqueConstraint("source_id", "external_request_id", name="uq_requests_source_external"),
        sa.ForeignKeyConstraint(
            ["source_id", "agency_code"],
            ["agencies.source_id", "agencies.agency_code"],
            name="fk_requests_reported_agency",
        ),
        nonblank("external_request_id"),
        nonblank("reported_agency_name"),
        nonblank("mapping_version"),
        sa.Index("ix_requests_created_page", sa.desc("created_at"), sa.desc("request_id")),
        sa.Index(
            "ix_requests_position",
            "position",
            postgresql_using="gist",
            postgresql_where=sa.text("position IS NOT NULL"),
        ),
    )

    request_id: Mapped[int] = mapped_column(
        sa.BigInteger, sa.Identity(always=True), primary_key=True
    )
    source_id: Mapped[int] = mapped_column(sa.ForeignKey("data_sources.source_id"))
    external_request_id: Mapped[str] = mapped_column(KEY_TEXT)
    agency_code: Mapped[str | None] = mapped_column(KEY_TEXT)
    reported_agency_name: Mapped[str | None] = mapped_column(sa.Text)
    category_id: Mapped[int | None] = mapped_column(sa.ForeignKey("categories.category_id"))
    category_detail: Mapped[str | None] = mapped_column(sa.Text)
    status: Mapped[str | None] = mapped_column(sa.Text)
    created_at: Mapped[datetime | None] = mapped_column(sa.DateTime(timezone=False))
    closed_at: Mapped[datetime | None] = mapped_column(sa.DateTime(timezone=False))
    resolution_action_updated_at: Mapped[datetime | None] = mapped_column(
        sa.DateTime(timezone=False)
    )
    administrative_area: Mapped[str | None] = mapped_column(sa.Text)
    community_board: Mapped[str | None] = mapped_column(sa.Text)
    postal_code: Mapped[str | None] = mapped_column(sa.Text)
    submission_channel: Mapped[str | None] = mapped_column(sa.Text)
    position: Mapped[WKBElement | None] = mapped_column(
        Geography("POINT", 4326, spatial_index=False)
    )
    source_row_updated_at: Mapped[datetime | None] = mapped_column(sa.DateTime(timezone=True))
    source_observed_at: Mapped[datetime] = mapped_column(sa.DateTime(timezone=True))
    ingested_at: Mapped[datetime] = mapped_column(
        sa.DateTime(timezone=True), server_default=sa.func.now()
    )
    mapping_version: Mapped[str] = mapped_column(sa.Text)
