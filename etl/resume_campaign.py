"""Supervise bounded recovery of a stopped transport only. Never retry DQ or capacity gates."""

import argparse
import json
import subprocess
import sys
import time

from etl.campaign import STATE, STATUS, check_coverage, exclusive, save, source_coverage
from etl.fetch_nyc311 import canonical, digest, verified
from etl.month_scope import PRIVATE, Month

RECOVERY = PRIVATE / "network-resumes-v1.json"
TRANSIENT = {
    f"official source unavailable ({s})"
    for s in (
        "HTTP 502",
        "HTTP 503",
        "HTTP 504",
        "URLError",
        "TimeoutError",
        "ConnectionResetError",
    )
}


def permit() -> None:
    with exclusive():
        status = json.loads(STATUS.read_bytes())
        if status["status"] != "stopped" or status.get("source_error") not in TRANSIENT:
            raise ValueError("not a recoverable transport stop")
        state = json.loads(STATE.read_bytes())
        month = Month(len(state["months"]) - 1)
        spec = month.spec()
        path = month.root / "manifest.json"
        m = verified(month.root, month=month, complete=False) if path.exists() else None
        frontier = [month.index, digest(canonical(m)) if m else None]
        history = json.loads(RECOVERY.read_bytes()) if RECOVERY.exists() else {"frontiers": []}
        if frontier in history["frontiers"] or len(history["frontiers"]) >= 6:
            raise ValueError("recovery limit reached; no repeated restart at a stalled frontier")
        last = m["pages"][-1]["last"] if m and m["complete"] else None
        obs = source_coverage(spec, last)
        check_coverage(obs, spec["cap"], final=last is not None)
        history["frontiers"].append(frontier)
        save(RECOVERY, history)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--authorize", required=True, choices=["2025-01:2025-10/3500000"])
    args = parser.parse_args()
    while True:
        time.sleep(60)  # no tight retry on a failing public endpoint
        permit()
        proc = subprocess.run([sys.executable, "-m", "etl.campaign", "--authorize", args.authorize])
        if proc.returncode == 0:
            return
        if json.loads(STATUS.read_bytes()).get("source_error") not in TRANSIENT:
            raise SystemExit(proc.returncode)


if __name__ == "__main__":
    main()
