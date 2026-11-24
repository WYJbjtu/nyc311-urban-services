"""Unit tests for the pure ETL parsing rules (no database required)."""

from __future__ import annotations

from datetime import datetime

import pytest

from etl.transforms import (
    is_five_digit_zip,
    is_nyc_bbox,
    is_world_coordinate,
    normalise_text,
    parse_float,
    parse_timestamp,
)


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("  BROOKLYN ", "BROOKLYN"),
        ("", None),
        ("   ", None),
        (None, None),
    ],
)
def test_normalise_text(raw: str | None, expected: str | None) -> None:
    assert normalise_text(raw) == expected


def test_parse_timestamp_accepts_source_format() -> None:
    assert parse_timestamp("2024-11-01T00:00:06.000") == datetime(2024, 11, 1, 0, 0, 6)


@pytest.mark.parametrize("raw", ["", "   ", None, "not-a-date", "2024-13-01 00:00:00"])
def test_parse_timestamp_rejects_bad_values(raw: str | None) -> None:
    assert parse_timestamp(raw) is None


def test_parse_float() -> None:
    assert parse_float("40.6868") == pytest.approx(40.6868)
    assert parse_float(" -73.8736 ") == pytest.approx(-73.8736)


@pytest.mark.parametrize("raw", ["", None, "n/a", "-73,87"])
def test_parse_float_rejects_bad_values(raw: str | None) -> None:
    assert parse_float(raw) is None


def test_is_world_coordinate() -> None:
    assert is_world_coordinate(-73.87, 40.68)
    assert not is_world_coordinate(181.0, 40.0)
    assert not is_world_coordinate(-73.87, None)
    assert not is_world_coordinate(None, None)


def test_is_nyc_bbox_is_a_warning_layer() -> None:
    assert is_nyc_bbox(-73.87, 40.68)
    assert not is_nyc_bbox(-70.0, 40.68)
    assert not is_nyc_bbox(None, 40.68)


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("11208", True),
        ("00123", True),
        ("1120", False),
        ("112088", False),
        ("1120a", False),
        ("", False),
        (None, False),
    ],
)
def test_is_five_digit_zip(raw: str | None, expected: bool) -> None:
    assert is_five_digit_zip(raw) is expected
