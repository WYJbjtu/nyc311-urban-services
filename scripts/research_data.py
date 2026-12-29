"""One maintenance lock and one durable operation log per source. No web write endpoint."""

import argparse
import fcntl
import json
import os
import subprocess
import sys
from datetime import UTC, datetime

from backend.app.db.edition import ROOT

JOBS = {
    "311": "refresh311",
    "hpd": "refresh_hpd",
    "weather": "refresh_weather",
    "acs": "refresh_acs",
    "market": "refresh_market",
    "transit": "refresh_transit",
    "transit-history": "refresh_transit_history",
}


def status(as_json: bool) -> None:
    from backend.app.services import transit_store
    from backend.app.services.research_status import datasets
    from scripts import refresh_transit_history

    history = refresh_transit_history.status()
    transit = transit_store.status() if (transit_store.ROOT / "accepted.json").exists() else None
    if as_json:
        print(
            json.dumps(
                {"datasets": datasets(), "transit": transit, "transit-history": history},
                indent=2,
                ensure_ascii=False,
            )
        )
        return
    for row in datasets():
        print(
            f"{row['id']:12} {row['count']:>10,}  {row['first'] or 'reference'} → "
            f"{row['last'] or 'snapshot'}  complete through {row['complete_through'] or '—'}"
        )
        print(
            " " * 15,
            "edition",
            row["edition"],
            "published",
            row["published"] or "unknown",
            "last refresh",
            row["last_refresh"],
        )
        if row["missing"] or row.get("partial"):
            print(" " * 15, "missing:", row["missing"], "partial:", row.get("partial", []))
    if transit is None:
        print("transit      no accepted network")
    else:
        print("transit     ", transit["edition"], "scheduled service · America/New_York")
        for feed in transit["feeds"]:
            print(
                f"{feed['feed']:12} {feed['trips']:>10,} trips  {feed['start']} → {feed['end']}  "
                f"version {feed['version']}  acquired {feed['acquired']}"
            )
    print("transit-history", history["edition"] or "no accepted history")
    for source in history["sources"]:
        print(
            f"{source['id']:12} {source['rows']:>10,} rows  {source['first']} → {source['last']}  "
            f"published {source['published']}  acquired {source['acquired']}"
        )
        print(" " * 15, *source["notes"])


def maintain(action: str, source: str) -> int:
    base = ROOT.parent / "maintenance"
    base.mkdir(parents=True, exist_ok=True)
    with (base / "active.lock").open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise SystemExit("Another data operation is running.") from None
        if action == "rollback" and source == "all":
            raise SystemExit("Select one source to roll back.")
        stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%S.%fZ")
        failed = False
        for key, module in JOBS.items():
            if source not in ("all", key):
                continue
            receipt = base / f"{stamp}-{key}-{action}.log"
            print(key, action, "→", receipt.relative_to(ROOT.parents[2]), flush=True)
            with receipt.open("xb") as file:
                run = subprocess.run(
                    [sys.executable, "-Bu", "-m", f"scripts.{module}", action],
                    stdout=file,
                    stderr=subprocess.STDOUT,
                    env=dict(os.environ, CITYQUERY_RESEARCH="0"),
                    pass_fds=(lock.fileno(),),
                )
            failed |= bool(run.returncode)
            if run.returncode:
                print(key, "failed. Inspect local receipt; do not remove staging.", flush=True)
                if action in {"refresh", "rollback"}:
                    break
            else:
                print(key, "OK", flush=True)
                if action == "check":
                    print(receipt.read_text()[-2000:])
        return int(failed)


def main() -> None:
    os.umask(0o077)
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "command",
        choices=[
            "data-status",
            "refresh-data",
            "check-data",
            "verify-data",
            "rollback-data",
            "resume-data",
        ],
    )
    parser.add_argument("source", nargs="?", default="all", choices=["all", *JOBS])
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args()
    if args.command == "data-status":
        if args.source != "all":
            parser.error("data-status reports all accepted editions")
        status(args.json)
    else:
        if args.json:
            parser.error("--json is available for data-status")
        action = args.command.split("-")[0]
        sys.exit(maintain("refresh" if action == "resume" else action, args.source))


if __name__ == "__main__":
    main()
