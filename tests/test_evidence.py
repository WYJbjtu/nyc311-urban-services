"""Benchmark privacy defaults and independent oracle regression checks."""

import pytest

from benchmarks.parity import verify
from benchmarks.run_benchmark import selected_contracts
from benchmarks.summary import nodes


def test_private_plan_fields_never_exported() -> None:
    plan = {
        "Node Type": "Index Scan",
        "Index Name": "test_index",
        "Filter": "private",
        "Plans": [{"Node Type": "Sort", "Sort Key": ["private"], "Sort Space Used": 25}],
    }
    assert nodes(plan) == [
        {"Node Type": "Index Scan", "Index Name": "test_index"},
        {"Node Type": "Sort", "Sort Space Used": 25},
    ]
    assert all(q.name != "q5_radius_search" for q in selected_contracts(None))
    with pytest.raises(ValueError, match="redacted"):
        selected_contracts(["q5_radius_search"])


def test_parity_precedes_timing() -> None:
    with pytest.raises(RuntimeError):
        verify([(None, 0)], [(None, None)])
    with pytest.raises(RuntimeError):
        verify([("A", 1), ("B", 1)], [("B", 1), ("A", 1)])
