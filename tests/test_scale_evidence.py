"""Published aggregate v1 artifacts must agree without needing private files or a live DB."""

import json
from pathlib import Path

from benchmarks.summary import PLAN_KEYS

EVIDENCE = Path(__file__).resolve().parents[1] / "docs/evidence"


def artifact(name: str) -> dict:
    return json.loads((EVIDENCE / f"scale-{name}-v1.json").read_bytes())


def test_scale_dispositions_and_budget() -> None:
    report = artifact("ingestion")
    months = report["months"]
    assert (
        len(report["complete_months"]) == len(months) == 10 and not report["remaining_not_started"]
    )
    for m in months:
        assert m["captured"] == m["landed"] == m["terminal"] == sum(m["dispositions"].values())
        assert (
            m["after_count"]["rows"]
            == m["after_count"]["keys"]
            == m["before_count"]["rows"]
            == m["captured"]
        )
        assert (
            m["after_count"]["after_last"] == 0
            and m["dq"]["status"] == "passed"
            and m["accepted_checkpoint"]
        )
    assert 5000 + report["dispositions"]["insert"] == report["accepted_facts"] == 3022059
    b = report["budget"]
    assert b["limit"] == b["reserved"] + b["remaining"] == 3500000 and b["reserved"] == sum(
        m["reserved"] for m in months
    )


def test_only_measured_tiers_and_redacted_plans() -> None:
    digest = artifact("ingestion")["months"][-1]["population_digest"]
    for tier in ("100000", "1000000"):
        d = artifact(tier)
        assert d["freeze"]["population_digest"] == digest and d["eligible"] == 3018653
        t = d["tiers"][tier]
        for variant in ("baseline", "candidate"):
            assert len(t[variant]["queries"]) == 9
            for result in t[variant]["queries"].values():
                assert (
                    result["parity"] == "passed"
                    and not {"longitude", "latitude"} & result["parameters"].keys()
                )
                for trial in result["layouts"].values():
                    assert trial["repetitions"] == 5
                    assert all(node.keys() <= set(PLAN_KEYS) for node in trial["median_run_nodes"])
    stop = artifact("3000000-stop")
    assert stop["population_digest"] == digest and stop["persisted_measurements"] is None
    primary = artifact("api")
    assert primary["population_digest"] == digest and primary["status"] == "failed"
    assert primary["routes"]["borough/boards"]["db_errors"] == ["query_canceled"]
    assert artifact("boards")["population_digest"] == digest
