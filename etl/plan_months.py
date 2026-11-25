"""Count-only survey: plan complete 2025 months; never request individual records."""

import argparse
import json
from datetime import UTC, date, datetime
from pathlib import Path

from etl.acquisition_budget import LIMIT as BUDGET
from etl.fetch_nyc311 import BASE, atomic, records, request

TARGET = 3_000_000
MONTHS = [date(2025, i, 1).isoformat() for i in range(1, 13)] + ["2026-01-01"]


def where(start: str, end: str) -> str:
    return f"created_date >= '{start}T00:00:00' AND created_date < '{end}T00:00:00'"


def choose(counts: dict[str, int]) -> tuple[str, str, int]:
    if set(counts) != set(MONTHS[:-1]) or any(
        type(n) is not int or n <= 0 for n in counts.values()
    ):
        raise ValueError("incomplete monthly count survey")
    choices = []
    for i in range(12):
        for j in range(i + 1, 13):
            n = sum(counts[m] for m in MONTHS[i:j])
            if n <= BUDGET:
                choices.append((abs(n - TARGET), i - j, MONTHS[i], MONTHS[j], n))
    if not choices:
        raise ValueError("no complete month fits the record budget")
    _, _, start, end, n = min(choices)
    return start, end, n


def survey() -> dict:
    group = "date_trunc_ym(created_date)"
    q = {
        "$select": f"{group} as month,count(*) as n",
        "$group": group,
        "$where": where(MONTHS[0], MONTHS[-1]),
        "$order": "month",
        "$limit": "13",
    }
    rows = records(request(q), ("month", "n"))
    counts = {datetime.fromisoformat(r["month"]).date().isoformat(): int(r["n"]) for r in rows}
    if len(rows) != len(counts):
        raise ValueError("duplicate months")
    start, end, n = choose(counts)
    # Observe the chosen interval independently. Restrict borough to five known literals:
    # never publish unexpected free text from a portal group key.
    areas = ["BRONX", "BROOKLYN", "MANHATTAN", "QUEENS", "STATEN ISLAND"]
    area_q = {
        "$select": "borough,count(*) as n",
        "$where": where(start, end) + " AND borough in (" + ",".join(repr(a) for a in areas) + ")",
        "$group": "borough",
        "$limit": "6",
    }
    area_counts = {r["borough"]: int(r["n"]) for r in records(request(area_q), ("borough", "n"))}
    if set(area_counts) != set(areas) or min(area_counts.values()) < 1:
        raise ValueError("five-borough coverage not confirmed")
    diversity_q = {
        "$select": (
            "count(*) as n,count(distinct agency) as agencies,"
            "count(distinct complaint_type) as categories"
        ),
        "$where": where(start, end),
    }
    (diversity,) = records(request(diversity_q), ("n", "agencies", "categories"))
    d = {k: int(v) for k, v in diversity.items()}
    if d["agencies"] < 2 or d["categories"] < 2:
        raise ValueError("single agency/category population")
    return {
        "source": BASE,
        "observed_at_utc": datetime.now(UTC).isoformat(),
        "type": "live source estimates only",
        "month_counts": counts,
        "target": TARGET,
        "acquisition_ceiling_records": BUDGET,
        "planned_start_inclusive": start,
        "planned_end_exclusive": end,
        "planned_source_count": n,
        "interval_recount": d["n"],
        "same_count": d["n"] == n,
        "distinct_nonnull_agencies": d["agencies"],
        "distinct_nonnull_categories": d["categories"],
        "known_borough_counts": area_counts,
        "queries": [q, area_q, diversity_q],
        "request_records_downloaded": 0,
    }


def main() -> None:
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--output", required=True, type=Path)
    output = cli.parse_args().output
    result = survey()
    atomic(output, (json.dumps(result, indent=2) + "\n").encode())
    if not result["same_count"]:
        raise SystemExit("live counts changed; replan before acquiring")


if __name__ == "__main__":
    main()
