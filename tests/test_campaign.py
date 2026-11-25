"""Bounded campaign rehearsals. Do not use a live page or the application DB."""

import json
from contextlib import nullcontext
from pathlib import Path

import pytest
from test_acceptance import migrate
from test_capture import body, source

from backend.app.db.migration_target import project_connection
from etl import campaign as run
from etl import fetch_nyc311 as fetch
from etl import resume_campaign as recovery
from etl.acquisition_budget import balance, initialize, reserve
from etl.month_scope import Month


def test_month_authority() -> None:
    month = Month(0)
    s = month.spec()
    month.bind(month.root, s)
    for k, v in [("start", "2024-12-01"), ("cap", 3_500_000), ("plan_sha256", "bad")]:
        with pytest.raises(ValueError):
            month.bind(month.root, {**s, k: v})
    with pytest.raises(ValueError):
        month.bind(month.root.parent, s)
    with pytest.raises(ValueError):
        fetch.acquire(month.root, s)  # pilot cannot adopt even a valid campaign spec
    for bad in ({"rows": 1, "keys": 1, "after_last": 1}, {"rows": 2, "keys": 1, "after_last": 0}):
        with pytest.raises(ValueError):
            run.check_coverage(bad, 1, final=True)


def test_recovery_is_bounded(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    for name in ("STATE", "STATUS", "RECOVERY"):
        monkeypatch.setattr(recovery, name, tmp_path / name)
    monkeypatch.setattr(recovery, "exclusive", nullcontext)
    monkeypatch.setattr(Month, "root", property(lambda _: tmp_path / "capture"))
    monkeypatch.setattr(
        recovery, "source_coverage", lambda s, last: {"rows": s["cap"], "keys": s["cap"]}
    )
    run.save(recovery.STATE, {"months": [{}]})
    run.save(recovery.STATUS, {"status": "stopped", "source_error": "unrelated"})
    with pytest.raises(ValueError, match="not a recoverable"):
        recovery.permit()
    run.save(
        recovery.STATUS,
        {"status": "stopped", "source_error": "official source unavailable (HTTP 503)"},
    )
    recovery.permit()
    with pytest.raises(ValueError, match="limit reached"):
        recovery.permit()


def test_month_crash_then_restart(
    scratch_db: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    month = Month(0)
    spec = {**month.spec(), "cap": 2, "page_size": 1}
    monkeypatch.setattr(Month, "root", property(lambda _: tmp_path / "month"))
    monkeypatch.setattr(Month, "spec", lambda _: spec)
    ledger = tmp_path / "ledger"
    initialize(ledger)
    monkeypatch.setattr(run, "LEDGER", ledger)
    monkeypatch.setattr(run, "STATE", tmp_path / "journal.json")
    monkeypatch.setattr(run, "balance", lambda: balance(ledger))
    monkeypatch.setattr(run, "resources", lambda c: {"capacity": {"wsl_bytes": {"swap_free": 100}}})
    monkeypatch.setattr(
        run,
        "source_coverage",
        lambda s, last=None: {"rows": 2, "keys": 2, "after_last": 0 if last else None},
    )
    interrupted = True

    def send(q: dict, *, month: Month | None = None) -> bytes:
        nonlocal interrupted
        if month is None:
            return b"n\n2\n"
        reserve(1, ledger, scope=(month.index, fetch.digest(fetch.canonical(q))))
        second = "unique_key >" in q["$where"]
        if second and interrupted:
            interrupted = False
            raise TimeoutError
        return body([source("002" if second else "001")])

    monkeypatch.setattr(fetch, "request", send)
    state = {"binding": {"pilot_rows": 0}, "months": []}
    migrate(scratch_db)
    with project_connection(scratch_db) as c:
        with pytest.raises(TimeoutError):
            run.run_month(c, state, month)
        assert balance(ledger) == (2, 2) and "accepted_at" not in state["months"][0]
        original = run.report
        monkeypatch.setattr(
            run, "report", lambda *a, **kw: (_ for _ in ()).throw(RuntimeError("crash after facts"))
        )
        with pytest.raises(RuntimeError, match="after facts"):
            run.run_month(c, state, month)
    monkeypatch.setattr(run, "report", original)
    state = json.loads(run.STATE.read_bytes())  # fresh process: only durable state survives
    with project_connection(scratch_db) as c:
        run.run_month(c, state, month)
        cp = state["months"][0]
        assert (
            balance(ledger) == (3, 3) and cp["accepted_at"] and cp["dq"]["actions"] == {"insert": 2}
        )
        assert cp["accepted_observations"] == 2 and cp["dq"]["population"]["requests"] == 2
