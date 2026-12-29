"""Mock the reader responses, never mutate an installed edition or the pinned artifact."""

from collections.abc import Callable
from datetime import datetime
from pathlib import Path
from unittest.mock import MagicMock

import pytest
from sqlalchemy import Connection

from backend.app.ai.contracts import Question
from backend.app.ai.fake import Deterministic
from backend.app.ai.orchestrator import ToolCallingStrategy
from backend.app.ai.telemetry import classify
from backend.app.services import atlas, coverage, evidence, queries
from evaluation.ai.oracle import VERSION


def synthetic() -> tuple[MagicMock, dict, dict, list[tuple]]:
    receipt = evidence.receipt("scale-ingestion-v1")
    pop = receipt["months"][-1]["dq"]["population"]
    parts = [(m["manifest_sha256"], m["captured"]) for m in receipt["months"]]
    meta = dict(
        source_key="nyc-open-data:erm2-nwe9",
        dataset_url="unused",
        accepted_count=receipt["accepted_facts"],
        min_created_at=datetime.fromisoformat(pop["first_created"]),
        max_created_at=datetime.fromisoformat(pop["last_created"]),
        latest_observed_at=datetime.fromisoformat(pop["last_observed"]),
        latest_ingested_at=datetime.fromisoformat(pop["last_accepted"]),
        month_counts=[
            receipt["accepted_facts"] - receipt["accepted_in_target"],
            *(n for _, n in parts),
        ],
    )
    c = MagicMock(spec=Connection)
    result = c.exec_driver_sql.return_value
    result.mappings.return_value.one.return_value = meta
    result.scalar_one.return_value = True
    result.all.return_value = parts
    return c, meta, receipt, parts


def test_one_scan_per_snapshot_without_reusing_accepted_state() -> None:
    c, meta, _, _ = synthetic()
    verified = coverage.assistant_dataset(c)
    assert verified["coverage"]["version"] == VERSION and "month_counts" not in verified
    meta["month_counts"][1] -= 1
    meta["month_counts"][2] += 1  # same population and extrema, stale monthly partition
    assert coverage.assistant_dataset(c)["coverage"] == {"status": "unverified"}
    sql = c.exec_driver_sql.call_args_list
    assert [classify(x.args[0]) for x in sql] == [
        "population_and_months",
        "manifest",
        "manifest",
    ] * 2
    query, params = sql[0].args
    assert query.count("count(*) FILTER") == 11 and len(params) == 22
    assert params[0] == datetime(2024, 12, 1) and params[-1] == datetime(2025, 11, 1)
    assert params[1:-1:2] == params[2::2]
    assert "created_at >= %s AND created_at < %s" in query
    assert "bool_and(accepted)" in sql[2].args[0]


@pytest.mark.parametrize(
    "field",
    [
        "accepted_count",
        "min_created_at",
        "max_created_at",
        "latest_observed_at",
        "latest_ingested_at",
    ],
)
def test_each_global_fact_check_is_required(field: str) -> None:
    c, meta, _, _ = synthetic()
    meta[field] = None
    assert coverage.assistant_dataset(c)["coverage"] == {"status": "unverified"}
    assert c.exec_driver_sql.call_count == 1


@pytest.mark.parametrize("bad", ["null_or_outside", "pilot", "absent", "parts", "checkpoint", "dq"])
def test_stale_population_and_bad_manifest(bad: str, monkeypatch: pytest.MonkeyPatch) -> None:
    c, meta, receipt, parts = synthetic()
    if bad == "null_or_outside":
        # Even if expected counts were inconsistent, a missing fact cannot disappear.
        receipt["accepted_in_target"] += 1
        meta["month_counts"][0] -= 1
    if bad == "pilot":
        meta["month_counts"][0] -= 1
        meta["month_counts"][1] += 1
    if bad == "absent":
        c.exec_driver_sql.return_value.scalar_one.return_value = False
    if bad == "parts":
        parts.pop()
    if bad == "checkpoint":
        receipt["months"][0]["accepted_checkpoint"] = False
    if bad == "dq":
        receipt["months"][0]["dq"]["status"] = "failed"
    monkeypatch.setattr(evidence, "receipt", lambda name: receipt)
    assert coverage.assistant_dataset(c)["coverage"] == {"status": "unverified"}


def test_month_partition_is_calendar_based_and_rejects_overlap() -> None:
    receipt = {"months": [{"month": "2024-02-01"}]}
    assert coverage.month_bounds(receipt)["2024-02-01"] == (
        datetime(2024, 2, 1),
        datetime(2024, 3, 1),
    )
    for m in ("2024-02-01", "2024-01-02", "2024-12-01"):
        with pytest.raises(ValueError):
            coverage.month_bounds({"months": receipt["months"] + [{"month": m}]})


@pytest.mark.anyio
async def test_recheck_receipt_and_fail_closed_before_either_member(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    c, meta, _, _ = synthetic()
    assert coverage.assistant_dataset(c)["coverage"]["version"] == VERSION
    monkeypatch.setattr(evidence, "DIR", tmp_path)
    (tmp_path / "scale-ingestion-v1.json").write_text("{}")
    del meta["month_counts"]
    c.exec_driver_sql.reset_mock()
    monkeypatch.setattr(atlas, "stats", lambda *_: pytest.fail("unverified aggregate"))

    async def snapshot(work: Callable) -> None:
        work(c)

    result = await ToolCallingStrategy(Deterministic()).run(
        Question(message="Compare Manhattan and Brooklyn in May 2025"), snapshot
    )
    assert result.status == "unverified" and not result.evidence and not result.history
    assert not result.references and not result.actions
    assert result.execution.tool_calls == 2 and len(result.execution.operations) == 1
    c.exec_driver_sql.assert_called_once_with(queries.DATASET_SQL)
