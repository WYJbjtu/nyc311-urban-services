"""Admission of a frozen scale population; never admit a pilot or in-progress month."""

import json
from dataclasses import dataclass

from sqlalchemy import Connection

from etl.acquisition_budget import balance
from etl.campaign import STATE, STATUS
from etl.fetch_nyc311 import SOURCE, canonical, digest
from etl.fingerprint import ordered_digest
from etl.month_scope import MONTHS, PLAN_SHA

TIERS = (100_000, 1_000_000, 3_000_000)


@dataclass(frozen=True)
class Freeze:
    acceptance: dict
    eligible: int

    def tier(self, tiers: list[int], start: str, end: str, order: str) -> None:
        if (
            len(tiers) != 1
            or tiers[0] not in TIERS
            or tiers[0] > self.eligible
            or (start, end, order)
            != (MONTHS[0], self.acceptance["spec"]["end"], "cityquery-hash-v1")
        ):
            raise ValueError("outside frozen comparison scope")


def freeze(c: Connection) -> Freeze:
    # Caller holds the same exclusive campaign lock throughout all measurements and
    # has revalidated the durable journal, all manifests, budget, and pilot inventory.
    state = json.loads(STATE.read_bytes())
    status = json.loads(STATUS.read_bytes())
    months = state["months"]
    if status["status"] == "accepted":
        valid = len(months) == 10 and tuple(months[-1]["budget_after"]) == balance()
    elif status["status"] == "stopped" and (
        status.get("source_error") or status.get("budget_stop")
    ):
        # Upstream-only stop: the following prefix is private files only. Never
        # benchmark across a partial fact write, failed DQ, or failed resource gate.
        valid = bool(
            months and "manifest_sha256" not in months[-1] and tuple(status["balance"]) == balance()
        )
        months = months[:-1]
    else:
        valid = False
    if (
        not months
        or not valid
        or state["binding"]["plan_sha256"] != PLAN_SHA
        or tuple(m["month"] for m in months) != MONTHS[: len(months)]
        or any(not m.get("accepted_at") or m["dq"]["status"] != "passed" for m in months)
    ):
        raise ValueError("no closed, reconciled benchmark population")
    end = MONTHS[len(months)]
    fp = ordered_digest(c, "public.service_requests")
    if fp != months[-1]["population_digest"]:
        raise ValueError("accepted population changed")
    n, eligible = c.exec_driver_sql(
        "SELECT count(*),count(*) FILTER(WHERE created_at>=%s AND created_at<%s) "
        "FROM public.service_requests",
        (MONTHS[0], end),
    ).one()
    if n != months[-1]["dq"]["population"]["requests"] or n - eligible != 3406:
        raise ValueError("outside approved population")
    return Freeze(
        dict(
            plan_sha256=PLAN_SHA,
            capture_chain_sha256=digest(canonical([m["manifest_sha256"] for m in months])),
            population_digest=fp,
            population=months[-1]["dq"]["population"],
            truncated=False,
            planned_window=[MONTHS[0], MONTHS[-1]],
            complete_months=[m["month"] for m in months],
            spec=dict(source=SOURCE, start=MONTHS[0], end=end),
        ),
        eligible,
    )
