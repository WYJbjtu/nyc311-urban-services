"""Offline aggregate checks; no NYC records, database or network required."""

from datetime import datetime, timedelta
from typing import Any

import pytest

from scripts.profile_nyc311 import (
    DATASET,
    LIMIT,
    META,
    REGION,
    STARTS,
    parameters,
    profile,
    spatial,
    summarize,
    temporal,
)


def test_bounded_non_overlapping_windows() -> None:
    starts = list(map(datetime.fromisoformat, STARTS))
    assert len(starts) * LIMIT == 5000
    assert all(b - a >= timedelta(days=1) for a, b in zip(starts[:-1], starts[1:], strict=True))
    assert parameters(STARTS[0], [REGION]) == {
        "$select": f"*, `{REGION}`",
        "$where": "created_date >= '2020-02-12T08:00:00' AND created_date < '2020-02-13T08:00:00'",
        "$order": "created_date ASC, unique_key ASC",
        "$limit": "500",
    }


def test_absence_duplicates_and_relationships() -> None:
    row = {"unique_key": "001", "descriptor": "A", "complaint_type": "One", "status": "Unknown"}
    rows = [row, row.copy(), {**row, "complaint_type": "Two"}, {"unique_key": " ", "status": None}]
    summary = summarize(rows, row.keys())
    assert summary["columns"]["unique_key"] == {
        "missing": 1,
        "missing_pct": 25,
        "distinct_present": 1,
    }
    assert summary["duplicate_excess_full_rows"] == 1
    assert summary["duplicate_excess_nonblank_keys"] == 2
    assert summary["dependencies"]["descriptor -> complaint_type"]["multi_valued"] == 1
    assert summary["frequencies"]["status"] == {"Unknown": 3}


def test_wall_times_not_instants() -> None:
    stats = temporal(
        [
            {"created_date": "2021-11-07T01:40:00.000", "closed_date": "2021-11-07T01:30:00.000"},
            {"created_date": "2021-03-14T02:30:00.000", "status": "Closed"},
            {"created_date": "2021-11-07T01:40:00Z", "closed_date": "unparseable"},
        ]
    )
    assert stats["naive_pairs"] == stats["negative"] == 1
    assert stats["formats"]["created_date"]["possible_fold"] == 1
    assert stats["formats"]["created_date"]["possible_gap"] == 1
    assert stats["formats"]["created_date"]["offset_present"] == 1
    assert stats["formats"]["closed_date"]["unparseable"] == 1
    assert stats["close_presence_by_status"]["Closed"]["missing_close"] == 1


def test_spatial_distinguishes_missing_invalid_and_disagreeing() -> None:
    stats = spatial(
        [
            {},
            {"longitude": "-74"},
            {"latitude": "NaN", "longitude": "-74"},
            {"latitude": 92, "longitude": 0, "location": {"type": "Point", "coordinates": [0, 92]}},
            {
                "latitude": "40.75",
                "longitude": "-74",
                "location": {"type": "Point", "coordinates": [-73, 41]},
            },
        ]
    )
    assert stats["counts"] == {
        "both_missing": 1,
        "one_missing": 1,
        "invalid_complete_pair": 2,
        "malformed_location": 1,
        "valid_pairs": 1,
        "outside_rough_nyc_box": 0,
        "comparable_points": 1,
        "point_disagrees_gt_1e-6_degrees": 1,
    }


def test_spatial_rejects_boolean_coordinates() -> None:
    stats = spatial(
        [
            {"longitude": True, "latitude": 40.75},
            {"longitude": -74, "latitude": False},
            {
                "longitude": "-74",
                "latitude": "40.75",
                "location": {"type": "Point", "coordinates": [False, 40.75]},
            },
        ]
    )
    assert stats["counts"] == {
        "invalid_complete_pair": 2,
        "valid_pairs": 1,
        "outside_rough_nyc_box": 0,
        "malformed_location": 1,
    }


@pytest.mark.parametrize(
    "metadata",
    [
        [],
        {"id": DATASET},
        {"id": DATASET, "columns": []},
        {"id": DATASET, "columns": [None]},
        {"id": DATASET, "columns": [{"fieldName": " "}]},
    ],
)
def test_profile_rejects_malformed_metadata_before_sampling(
    monkeypatch: pytest.MonkeyPatch, metadata: Any
) -> None:
    def fetch_metadata(url: str) -> Any:
        assert url == META, "invalid metadata must not trigger a data request"
        return metadata

    monkeypatch.setattr("scripts.profile_nyc311.fetch", fetch_metadata)
    with pytest.raises(ValueError, match="metadata"):
        profile()
