"""Produce aggregate campaign evidence from the stopped writer, its files, ledger and DB."""

import json
import sqlite3
from collections import Counter
from contextlib import closing

from etl.acquisition_budget import LEDGER, LIMIT, balance
from etl.campaign import STATE, STATUS, charged, exclusive, now, resources, save, settings
from etl.config import target
from etl.fetch_nyc311 import canonical, digest, verified
from etl.month_scope import MONTHS, PILOT, PILOT_SHA, PLAN_SHA, PRIVATE, Month, pinned


def summary() -> dict:
    state = json.loads(STATE.read_bytes())
    status = json.loads(STATUS.read_bytes())
    pilot = pinned(PILOT, PILOT_SHA)
    used, attempts = balance()
    months = []
    totals = Counter()
    captures = [pilot["capture"]]
    with target() as c:
        settings(c)
        sample = resources(c, enforce=False)
        with c.begin():
            c.exec_driver_sql("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
            for i, entry in enumerate(state["months"]):
                month = Month(i)
                data = {
                    k: entry[k]
                    for k in (
                        "month",
                        "started",
                        "accepted_at",
                        "before_count",
                        "latest_before_count",
                        "after_count",
                        "population_digest",
                        "before",
                        "last_resource_sample",
                        "after",
                    )
                    if k in entry
                }
                data.update(
                    accepted_checkpoint=bool(entry.get("accepted_at")),
                    captured=0,
                    pages=0,
                    landed=0,
                    terminal=0,
                    dispositions={},
                )
                if (month.root / "manifest.json").exists():
                    m = verified(month.root, month=month, complete=False)
                    captures.append(m["capture"])
                    pages = m["pages"]
                    if pages:
                        charged(month, pages)
                    clocks = [p["observed_at"] for p in pages]
                    data.update(
                        manifest_sha256=digest(canonical(m)),
                        pages=len(pages),
                        captured=sum(p["rows"] for p in pages),
                        source_bytes=sum(p["bytes"] for p in pages),
                        capture_complete=m["complete"] and not m["truncated"],
                        first_observed=min(clocks, default=None),
                        last_observed=max(clocks, default=None),
                    )
                    data["landed"] = c.exec_driver_sql(
                        "SELECT count(*) FROM etl_v2.raw_rows WHERE capture=%s", (m["capture"],)
                    ).scalar_one()
                    actions = dict(
                        c.exec_driver_sql(
                            "SELECT action,count(*) FROM etl_v2.decisions "
                            "WHERE capture=%s GROUP BY 1",
                            (m["capture"],),
                        ).all()
                    )
                    totals.update(actions)
                    data.update(dispositions=actions, terminal=sum(actions.values()))
                if "dq" in entry:
                    data["dq"] = {
                        k: entry["dq"][k]
                        for k in (
                            "status",
                            "errors",
                            "reason_counts",
                            "outside_bbox_observations",
                            "population",
                            "population_rates",
                            "borough_counts",
                        )
                    }
                months.append(data)
            n, inside = c.exec_driver_sql(
                "SELECT count(*),count(*) FILTER(WHERE created_at>=%s AND created_at<%s) "
                "FROM service_requests",
                (MONTHS[0], MONTHS[-1]),
            ).one()
            n_pilot = c.exec_driver_sql(
                """SELECT count(*) FROM etl_v2.decisions d JOIN service_requests r
                   ON r.external_request_id=d.external_key
                   WHERE d.capture=%s AND d.action='insert' """,
                (pilot["capture"],),
            ).scalar_one()
            if (
                n_pilot != 5000
                or n != 5000 + totals["insert"]
                or c.exec_driver_sql(
                    "SELECT count(*) FROM etl_v2.parts WHERE NOT(capture::text=ANY(%s))",
                    (captures,),
                ).scalar_one()
            ):
                raise ValueError("unexpected database population")
    with closing(sqlite3.connect(LEDGER.as_uri() + "?mode=ro", uri=True)) as db:
        if used:
            for i, month in enumerate(months):
                rows, attempts_month = db.execute(
                    "SELECT coalesce(sum(rows),0),count(*) FROM page_attempt WHERE month=?", (i,)
                ).fetchone()
                month.update(reserved=rows, page_attempts=attempts_month)
    return dict(
        evidence_version=1,
        measured_at=now(),
        execution=status,
        plan_sha256=PLAN_SHA,
        source_window=MONTHS[::10],
        upstream_snapshot_isolation=False,
        months=months,
        remaining_not_started=list(MONTHS[len(months) : 10]),
        complete_months=[m["month"] for m in months if m["accepted_checkpoint"]],
        retained_verified_records=sum(m["captured"] for m in months),
        dispositions=dict(totals),
        accepted_facts=n,
        accepted_in_target=inside,
        retained_pilot_keys=n_pilot,
        budget=dict(limit=LIMIT, reserved=used, remaining=LIMIT - used, page_attempts=attempts),
        final_resources=sample,
    )


def main() -> None:
    with exclusive():
        save(PRIVATE / "summary-v1.json", summary())


if __name__ == "__main__":
    main()
