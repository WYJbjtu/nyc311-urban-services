"""Run or resume the single approved 2025 campaign. No alternate paths, targets or caps."""

import argparse
import fcntl
import json
import os
import sqlite3
import subprocess
import time
from collections import Counter
from collections.abc import Iterator
from contextlib import closing, contextmanager
from datetime import UTC, datetime
from pathlib import Path

from sqlalchemy import Connection

from etl import fetch_nyc311 as fetch
from etl.acquisition_budget import LEDGER, LIMIT, balance
from etl.config import target
from etl.fingerprint import ordered_digest
from etl.month_scope import MONTHS, PILOT, PILOT_SHA, PLAN_SHA, PRIVATE, ROOT, Month, pinned
from etl.run_dq import report
from etl.run_etl import ingest
from etl.scale_preflight import ALLOWANCES, GIB, capacity

STATE = PRIVATE / "campaign-v1.json"
STATUS = PRIVATE / "status-v1.json"
PILOT_ROOT = ROOT / ".local/m23/new-year"


def now() -> str:
    return datetime.now(UTC).isoformat()


def save(path: Path, data: dict) -> None:
    fetch.atomic(path, (json.dumps(data, default=str, indent=2) + "\n").encode())


@contextmanager
def exclusive() -> Iterator[None]:
    if PRIVATE.resolve() != PRIVATE or LEDGER.resolve() != LEDGER or not LEDGER.is_file():
        raise ValueError("private ledger missing or redirected")
    subprocess.run(["git", "check-ignore", "-q", str(PRIVATE / "test.csv")], cwd=ROOT, check=True)
    with (PRIVATE / "campaign.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        yield


def settings(c: Connection) -> None:
    with c.begin():
        c.exec_driver_sql("SET statement_timeout='180s'")
        c.exec_driver_sql("SET temp_file_limit='1GB'")
        c.exec_driver_sql("SET lock_timeout='5s'")
        if c.exec_driver_sql(
            "SELECT current_database(),current_setting('temp_tablespaces'),"
            "current_setting('temp_file_limit'),current_setting('statement_timeout'),"
            "current_setting('lock_timeout')"
        ).one() != ("nyc311", "", "1GB", "3min", "5s"):
            raise ValueError("unexpected campaign session settings")


def resources(c: Connection, *, enforce: bool = True) -> dict:
    cap = capacity()
    with c.begin():
        sizes = dict(
            c.exec_driver_sql("""SELECT pg_database_size(current_database()) AS database_bytes,
            (SELECT sum(size)::bigint FROM pg_ls_waldir()) AS wal,
            (SELECT sum(pg_total_relation_size(oid))::bigint FROM pg_class
             WHERE relnamespace='etl_v2'::regnamespace AND relkind='r') AS raw_ledger_and_staging,
            (SELECT sum(pg_total_relation_size(oid))::bigint FROM pg_class
             WHERE relnamespace='public'::regnamespace AND relname IN
             ('service_requests','categories','data_sources','agencies'))
                AS normalized_and_indexes""")
            .mappings()
            .one()
        )
    sizes["source_files"] = sum(
        f.stat().st_size for d in (PRIVATE, PILOT_ROOT) for f in d.rglob("*") if f.is_file()
    )
    safe = cap["initial_capacity_check"] and not any(
        sizes[k] > ALLOWANCES[k] * GIB
        for k in ("source_files", "wal", "normalized_and_indexes", "raw_ledger_and_staging")
    )
    if enforce and not safe:
        raise ValueError("campaign capacity gate failed")
    return dict(at=now(), sizes=sizes, capacity=cap, passed=safe)


def source_coverage(s: dict, last: list[str] | None = None) -> dict:
    q = fetch.query(s)
    q["$select"] = "count(*) as n,count(distinct unique_key) as keys"
    (row,) = fetch.records(fetch.request(q), ("n", "keys"))
    tail = None
    if last:
        where = fetch.query(s, last, 1)["$where"]
        (r,) = fetch.records(fetch.request({"$select": "count(*) as n", "$where": where}), ("n",))
        tail = int(r["n"])
    return dict(at=now(), rows=int(row["n"]), keys=int(row["keys"]), after_last=tail)


def check_coverage(obs: dict, expected: int, *, final: bool) -> None:
    if obs["rows"] != expected or obs["keys"] != expected or (final and obs["after_last"] != 0):
        raise ValueError("source coverage drift or nonunique pagination key")


def charged(month: Month, pages: list[dict]) -> None:
    # A charge is never refunded. Multiple attempts can fund only the same exact query.
    used, attempts = balance()
    with closing(sqlite3.connect(LEDGER.as_uri() + "?mode=ro", uri=True)) as db:
        total = db.execute("SELECT coalesce(sum(rows),0),count(*) FROM page_attempt").fetchone()
        if total != (used, attempts):
            raise ValueError("unattributed ledger activity")
        charges = Counter(
            db.execute("SELECT query_sha256,rows FROM page_attempt WHERE month=?", (month.index,))
        )
    for p in pages:
        key = (fetch.digest(fetch.canonical(p["query"])), p["rows"])
        charges[key] -= 1
        if charges[key] < 0:
            raise ValueError("page lacks matching durable charge")


def inventory(c: Connection, state: dict, pilot: dict) -> int:
    """All landed captures must belong to this campaign or the retained pilot."""
    captures = {pilot["capture"]: pilot["manifest_sha256"]}
    for i, entry in enumerate(state["months"]):
        if entry["month"] != MONTHS[i] or (
            i + 1 < len(state["months"]) and not entry.get("accepted_at")
        ):
            raise ValueError("invalid month checkpoint order")
        if "manifest_sha256" in entry:
            month = Month(i)
            m = fetch.verified(month.root, month=month)
            if (
                fetch.digest(fetch.canonical(m)) != entry["manifest_sha256"]
                or entry["capture"] != m["capture"]
            ):
                raise ValueError("checkpoint manifest changed")
            charged(month, m["pages"])
            captures[m["capture"]] = entry["manifest_sha256"]
            if entry.get("accepted_at"):
                with c.begin():
                    parts = c.exec_driver_sql(
                        "SELECT page,checksum,observed,rows,accepted FROM etl_v2.parts "
                        "WHERE capture=%s ORDER BY page",
                        (m["capture"],),
                    ).all()
                    if parts != [
                        (i, p["sha256"], datetime.fromisoformat(p["observed_at"]), p["rows"], True)
                        for i, p in enumerate(m["pages"])
                    ]:
                        raise ValueError("durable part checkpoints changed")
                    actions = dict(
                        c.exec_driver_sql(
                            "SELECT action,count(*) FROM etl_v2.decisions "
                            "WHERE capture=%s GROUP BY 1",
                            (m["capture"],),
                        ).all()
                    )
                    if actions != entry["dq"]["actions"]:
                        raise ValueError("durable dispositions changed")
    with c.begin():
        for cid, mh in c.exec_driver_sql(
            "SELECT DISTINCT capture::text,manifest_hash FROM etl_v2.parts"
        ):
            if captures.get(cid) != mh:
                raise ValueError("unexpected landed capture")
        retained = c.exec_driver_sql(
            """SELECT count(*) FROM etl_v2.decisions d JOIN service_requests r
            ON r.external_request_id=d.external_key WHERE d.capture=%s AND d.action='insert' """,
            (pilot["capture"],),
        ).scalar_one()
        n, adds = c.exec_driver_sql("""SELECT (SELECT count(*) FROM service_requests),
            (SELECT count(*) FROM etl_v2.decisions WHERE action='insert')""").one()
        if retained != 5000 or n != adds or n > 5000 + balance()[0]:
            raise ValueError("unreconciled pilot or campaign population")
        last = state["months"][-1] if state["months"] else {}
        if last.get("accepted_at") or "manifest_sha256" not in last:
            accepted = [e for e in state["months"] if e.get("accepted_at")]
            expected = accepted[-1]["population_digest"] if accepted else pilot["population_digest"]
            if ordered_digest(c, "public.service_requests") != expected:
                raise ValueError("population differs from acceptance checkpoint")
    return n


def open_state(c: Connection, pilot: dict) -> dict:
    binding = dict(
        version=1,
        pilot_rows=pilot["population"]["requests"],
        plan_sha256=PLAN_SHA,
        pilot_sha256=PILOT_SHA,
        limit=LIMIT,
        allowances_gib=ALLOWANCES,
        ledger_inode=LEDGER.stat().st_ino,
    )
    if STATE.exists():
        state = json.loads(STATE.read_bytes())
        if state["binding"] != binding:
            raise ValueError("campaign authority changed")
    else:
        if balance() != (0, 0) or any(Month(i).root.exists() for i in range(10)):
            raise ValueError("campaign state missing; do not recreate")
        dq = report(c, PILOT_ROOT)
        if dq["status"] != "passed" or dq["manifest_sha256"] != pilot["manifest_sha256"]:
            raise ValueError("pilot DQ failed")
        state = dict(binding=binding, started=now(), months=[])
    inventory(c, state, pilot)
    save(STATE, state)
    return state


def run_month(c: Connection, state: dict, month: Month) -> None:
    s = month.spec()
    resource = resources(c)
    used, attempts = balance()
    if len(state["months"]) == month.index:
        last = state["months"][-1] if month.index else {}
        if (used, attempts) != tuple(last.get("budget_after", [0, 0])):
            raise ValueError("budget changed between months")
        entry = dict(
            month=MONTHS[month.index],
            before=resource,
            budget_before=[used, attempts],
            started=now(),
        )
        state["months"].append(entry)
        save(STATE, state)
    entry = state["months"][month.index]
    last_check = time.monotonic()

    def guard() -> None:
        nonlocal last_check
        if time.monotonic() - last_check >= 60:
            sample = resources(c)
            if (
                sample["capacity"]["wsl_bytes"]["swap_free"]
                < entry["before"]["capacity"]["wsl_bytes"]["swap_free"]
            ):
                raise ValueError("swap pressure during campaign")
            entry["last_resource_sample"] = sample
            save(STATE, state)
            last_check = time.monotonic()

    obs = source_coverage(s)
    entry["latest_before_count"] = obs
    entry.setdefault("before_count", obs)
    save(STATE, state)
    check_coverage(obs, s["cap"], final=False)
    existing = 0
    if (month.root / "manifest.json").exists():
        prefix = fetch.verified(month.root, complete=False, month=month)
        existing = sum(p["rows"] for p in prefix["pages"])
        if existing:
            charged(month, prefix["pages"])
    if LIMIT - used < s["cap"] - existing:
        raise ValueError("remaining budget cannot finish month")
    m = fetch.acquire(month.root, s, month=month, guard=guard)
    charged(month, m["pages"])
    entry["after_count"] = source_coverage(s, m["pages"][-1]["last"])
    save(STATE, state)
    check_coverage(entry["after_count"], s["cap"], final=True)
    digest = fetch.digest(fetch.canonical(m))
    if entry.get("manifest_sha256", digest) != digest:
        raise ValueError("month manifest changed")
    entry.update(manifest_sha256=digest, capture=m["capture"])
    save(STATE, state)
    resources(c)
    with c.begin():
        c.exec_driver_sql("CREATE TEMP TABLE campaign_permit(manifest_hash text PRIMARY KEY)")
        c.exec_driver_sql("INSERT INTO campaign_permit VALUES(%s)", (digest,))
    ingest(c, month.root, month=month, guard=guard)
    dq = report(c, month.root, month=month)
    entry["dq"] = dq
    save(STATE, state)
    if dq["status"] != "passed" or dq["truncated"] or dq["downloaded"] != s["cap"]:
        raise ValueError("month DQ failed")
    with c.begin():
        keys, accepted = c.exec_driver_sql(
            """SELECT count(DISTINCT external_key),count(*) FILTER (
             WHERE action IN ('insert','update','stale','replay'))
             FROM etl_v2.decisions WHERE capture=%s""",
            (m["capture"],),
        ).one()
        previous = (
            state["months"][month.index - 1]["dq"]["population"]["requests"]
            if month.index
            else state["binding"]["pilot_rows"]
        )
        if (
            keys != dq["downloaded"]
            or previous + dq["actions"].get("insert", 0) != dq["population"]["requests"]
        ):
            raise ValueError("unreconciled monthly keys")
        entry["accepted_observations"] = accepted
        entry["population_digest"] = ordered_digest(c, "public.service_requests")
        c.exec_driver_sql("DROP TABLE pg_temp.campaign_permit")
    entry.update(after=resources(c), budget_after=balance(), accepted_at=now())
    save(STATE, state)
    print("Accepted", entry["month"], dq["actions"], flush=True)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--authorize", required=True, choices=["2025-01:2025-10/3500000"])
    parser.parse_args()
    os.umask(0o077)
    with exclusive():
        history = []
        if STATUS.exists():
            prior = json.loads(STATUS.read_bytes())
            history = prior.pop("prior_runs", []) + [prior]
        status = dict(started=now(), status="running", prior_runs=history)
        save(STATUS, status)
        try:
            pilot = pinned(PILOT, PILOT_SHA)
            with target() as c:
                settings(c)
                state = open_state(c, pilot)
            for i in range(10):
                if len(state["months"]) > i and state["months"][i].get("accepted_at"):
                    continue
                with target() as c:
                    settings(c)
                    run_month(c, state, Month(i))
            status["status"] = "accepted"
        except Exception as exc:
            reason = (
                str(exc)
                if type(exc) is RuntimeError and str(exc).startswith("official source unavailable")
                else None
            )
            budget_stop = (
                type(exc) is ValueError and str(exc) == "remaining budget cannot finish month"
            )
            status.update(
                status="stopped",
                error=type(exc).__name__,
                source_error=reason,
                budget_stop=budget_stop,
            )
            # Do not serialize DBAPI parameters, source values, DSNs or HTTP URLs.
            raise
        finally:
            status.update(ended=now(), balance=balance())
            save(STATUS, status)


if __name__ == "__main__":
    main()
