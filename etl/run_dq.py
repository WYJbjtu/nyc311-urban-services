"""Gate a specific verified capture. Reports contain aggregates, never raw rows/points."""

import argparse
import json
from collections import Counter
from datetime import datetime
from pathlib import Path

from sqlalchemy import Connection

from etl.config import target
from etl.fetch_nyc311 import SOURCE, VERSION, atomic, canonical, digest, records, verified
from etl.mapping import Invalid, mapped
from etl.month_scope import Month
from etl.run_etl import PAYLOAD, SQL, STORED

ACTIONS = {"insert", "update", "duplicate", "stale", "conflict", "replay", "reject", "hold"}


def report(c: Connection, root: Path, *, month: Month | None = None) -> dict:
    m = verified(root, month=month)
    mh = digest(canonical(m))
    errors = set()
    reasons = Counter()
    actions = Counter()
    outside = 0

    def check(valid: bool, reason: str) -> None:
        if not valid:
            errors.add(reason)

    with c.begin():
        c.exec_driver_sql("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
        for i, p in enumerate(m["pages"]):
            args = (m["capture"], i)
            part = c.exec_driver_sql(
                "SELECT manifest_hash,checksum,rows,accepted,observed FROM etl_v2.parts "
                "WHERE capture=%s AND page=%s",
                args,
            ).first()
            if not part:
                errors.add("missing_raw_part")
                continue
            check(tuple(part[:4]) == (mh, p["sha256"], p["rows"], True), "part_checkpoint")
            check(part.observed == datetime.fromisoformat(p["observed_at"]), "observation_clock")
            rows = (
                c.exec_driver_sql(
                    """SELECT line,payload,external_key,action,reason FROM etl_v2.raw_rows
                    LEFT JOIN etl_v2.decisions USING(capture,page,line)
                    WHERE capture=%s AND page=%s ORDER BY line""",
                    args,
                )
                .mappings()
                .all()
            )
            check(
                [r["payload"] for r in rows] == records((root / p["file"]).read_bytes()),
                "raw_reconciliation",
            )
            facts = {
                r["external_request_id"]: r
                for r in c.exec_driver_sql(
                    STORED, {"source_key": SOURCE, "keys": [r["external_key"] for r in rows]}
                ).mappings()
            }
            # An identical duplicate must have a real representative in the same observation.
            representatives: dict[str, dict] = {}
            duplicates = []
            for j, r in enumerate(rows):
                action = r["action"]
                check(r["line"] == j and action in ACTIONS, "disposition")
                actions[action or "missing"] += 1
                reasons[r["reason"] or "missing"] += 1
                try:
                    row = mapped(r["payload"])
                except Invalid as e:
                    check(action == "reject" and r["reason"] == str(e), "rejection")
                    continue
                check(
                    action != "reject" and row["external_request_id"] == r["external_key"],
                    "mapped_key",
                )
                if action == "duplicate":
                    duplicates.append(row)
                elif action != "conflict":
                    key = row["external_request_id"]
                    check(key not in representatives, "multiple_winners")
                    representatives[key] = row
                outside += int(row["outside_bbox"])
                if action in ("insert", "update", "replay", "stale"):
                    fact = facts.get(row["external_request_id"])
                    if not fact:
                        errors.add("accepted_key_missing")
                        continue
                    check(fact["source_observed_at"] >= part.observed, "stale_winner")
                    if fact["source_observed_at"] == part.observed:
                        check(
                            action != "stale"
                            and fact["mapping_version"] == VERSION
                            and all(fact[k] == row[k] for k in (*PAYLOAD, "source_row_updated_at")),
                            "equal_payload",
                        )
            check(
                all(representatives.get(r["external_request_id"]) == r for r in duplicates),
                "unreconciled_duplicate",
            )
        population = dict(
            c.exec_driver_sql((SQL / "05_population.sql").read_text()).mappings().one()
        )
        n = c.exec_driver_sql("SELECT count(*) FROM service_requests").scalar_one()
        check(
            n == population["requests"] == population["keys"]
            and not population["orphans"]
            and not population["invalid_key"],
            "fact_integrity",
        )
        boroughs = dict(
            c.exec_driver_sql(
                "SELECT administrative_area,count(*) FROM service_requests GROUP BY 1"
            ).all()
        )
        landed = c.exec_driver_sql(
            "SELECT count(*) FROM etl_v2.parts WHERE capture=%s", (m["capture"],)
        ).scalar_one()
        check(landed == len(m["pages"]), "extra_part")
    downloaded = sum(p["rows"] for p in m["pages"])
    check(sum(actions.values()) == downloaded, "disposition_count")
    return dict(
        status="failed" if errors else "passed",
        errors=sorted(errors),
        capture=m["capture"],
        manifest_sha256=mh,
        spec=m["spec"],
        source_count=m["source_count"],
        truncated=m["truncated"],
        downloaded=downloaded,
        bytes=sum(p["bytes"] for p in m["pages"]),
        actions=dict(actions),
        reason_counts=dict(reasons),
        action_rates={k: v / downloaded for k, v in actions.items()},
        outside_bbox_observations=outside,
        population=population,
        borough_counts=[{"label": k, "requests": v} for k, v in boroughs.items()],
        population_rates={
            k: population[k] / n if n else None
            for k in (
                "missing_point",
                "missing_category",
                "missing_agency",
                "missing_borough",
                "unspecified_borough",
                "closed_no_date",
                "not_closed_dated",
                "negative_duration",
                "undated",
            )
        },
    )


def main() -> None:
    a = argparse.ArgumentParser(description=__doc__)
    a.add_argument("--dir", type=Path, required=True)
    a.add_argument("--output", type=Path)
    opts = a.parse_args()
    try:
        with target() as c:
            result = report(c, opts.dir)
    except Exception as e:
        result = {"status": "failed", "errors": ["verification_" + type(e).__name__]}
    text = json.dumps(result, indent=2, default=str) + "\n"
    if opts.output:
        atomic(opts.output, text.encode())
    print(text)
    raise SystemExit(int(result["status"] != "passed"))


if __name__ == "__main__":
    main()
