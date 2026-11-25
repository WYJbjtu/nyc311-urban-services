"""Bounded synthetic source responses only."""

import csv
import io
import json
from pathlib import Path

import pytest

from etl import fetch_nyc311 as fetch
from etl.mapping import Invalid, mapped


def source(key: str, day: str = "01", **updates: str) -> dict:
    return {
        **dict.fromkeys(fetch.FIELDS, ""),
        "unique_key": key,
        "created_date": f"2025-01-{day}T01:00:00",
        **updates,
    }


def body(rows: list[dict]) -> bytes:
    stream = io.StringIO(newline="")
    w = csv.DictWriter(stream, fetch.FIELDS)
    w.writeheader()
    w.writerows(rows)
    return stream.getvalue().encode()


def test_verified_recovery(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    s = fetch.spec("2025-01-01", "2025-02-01", "created_date", 2, 1)
    responses = iter([b"n\n3\n", body([source("001", descriptor="two\nlines")]), body([])])
    monkeypatch.setattr(fetch, "request", lambda q: next(responses))
    with pytest.raises(ValueError, match="short"):
        fetch.acquire(tmp_path, s)
    assert len(fetch.verified(tmp_path, complete=False)["pages"]) == 1

    def resume(q: dict) -> bytes:
        assert "$offset" not in q and "unique_key > '001'" in q["$where"] and q["$limit"] == "1"
        return body([source("002")])

    monkeypatch.setattr(fetch, "request", resume)
    m = fetch.acquire(tmp_path, s)
    assert m["complete"] and m["truncated"] and m["pages"][0]["rows"] == 1
    path = tmp_path / "page-0000.csv"
    path.write_bytes(path.read_bytes().replace(b"two", b"one"))
    with pytest.raises(ValueError, match="integrity"):
        fetch.acquire(tmp_path, s)


def test_legacy_and_projection(tmp_path: Path) -> None:
    (tmp_path / "month.csv").write_text("unique_key\n")
    with pytest.raises(ValueError):
        fetch.acquire(tmp_path, fetch.spec("2025-01-01", "2025-02-01", "created_date", 2, 1))
    with pytest.raises(ValueError):
        fetch.records(b"unique_key,address\n")
    with pytest.raises(ValueError):
        fetch.records(body([]) + b"x,y\n")
    with pytest.raises(ValueError):
        fetch.spec("2025-01-01", "2025-01-01", "created_date", 1, 1)


@pytest.mark.parametrize(
    "changes",
    [
        {"unique_key": " "},
        {"unique_key": " 001"},
        {"closed_date": "bad"},
        {"created_date": "2025-01-01T01:00:00Z"},
        {"portal_updated_at": "2025-01-01T01:00:00"},
        {"longitude": "NaN"},
        {"longitude": "1", "latitude": "1", "location": "POINT (1 2)"},
        {"longitude": "0", "latitude": "0", "location": "POINT (0 0)"},
    ],
)
def test_invalid_observation(changes: dict) -> None:
    with pytest.raises(Invalid):
        mapped({**source("001"), **changes})


def test_labels_and_wall_times() -> None:
    row = mapped(
        source(
            "0001",
            complaint_type=" Exact ",
            incident_zip="00123",
            status="UNKNOWN",
            borough="Unspecified",
            closed_date="2024-01-01T12:00:00",
        )
    )
    assert (
        row["category_label"] == " Exact "
        and row["external_request_id"] == "0001"
        and row["postal_code"] == "00123"
        and row["closed_at"] < row["created_at"]
        and row["lon"] is None
    )
    with pytest.raises(Invalid):
        mapped({"unique_key": "1"})


def test_dq_failure_process_exit(tmp_path: Path) -> None:
    import subprocess
    import sys

    out = tmp_path / "result.json"
    r = subprocess.run(
        [sys.executable, "-m", "etl.run_dq", "--dir", str(tmp_path), "--output", str(out)],
        capture_output=True,
        env={"PATH": "/usr/bin:/bin"},
    )
    assert r.returncode == 1 and json.loads(out.read_text())["status"] == "failed"
