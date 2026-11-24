"""Fetch the last N months of NYC 311 records into monthly CSV parts.

The Socrata endpoint is public; requests retry on timeouts, HTTP 503 and dropped
connections. Existing non-empty parts are reused, so the script is resumable and
never downloads a completed month twice.
"""

from __future__ import annotations

import argparse
import csv
import io
import json
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import UTC, date, datetime
from pathlib import Path

BASE = "https://data.cityofnewyork.us/resource/erm2-nwe9.csv"
PAGE = 50_000
ATTEMPTS = 6
USER_AGENT = "cityquery-etl/1.0 (course project)"
RETRYABLE = (urllib.error.HTTPError, urllib.error.URLError, TimeoutError, OSError)


def month_windows(start: date, end: date) -> list[tuple[str, str]]:
    """Return ``[(label, where_clause)]`` covering whole months from start to end."""
    windows: list[tuple[str, str]] = []
    year, month = start.year, start.month
    while (year, month) <= (end.year, end.month):
        next_year, next_month = (year + 1, 1) if month == 12 else (year, month + 1)
        low = f"{year:04d}-{month:02d}-01T00:00:00"
        high = f"{next_year:04d}-{next_month:02d}-01T00:00:00"
        windows.append(
            (f"{year:04d}-{month:02d}", f"created_date >= '{low}' AND created_date < '{high}'")
        )
        year, month = next_year, next_month
    return windows


def request_page(where: str, offset: int, limit: int) -> str:
    """Fetch one page, retrying transient failures with linear backoff."""
    query = urllib.parse.urlencode(
        {"$where": where, "$order": "created_date, unique_key", "$limit": limit, "$offset": offset}
    )
    url = f"{BASE}?{query}"
    last_error: Exception | None = None
    for attempt in range(ATTEMPTS):
        try:
            request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
            with urllib.request.urlopen(request, timeout=180) as response:
                return response.read().decode("utf-8", "replace")
        except RETRYABLE as error:  # pragma: no cover - network dependent
            last_error = error
            time.sleep(min(60, 5 * (attempt + 1)))
    raise RuntimeError(f"failed offset={offset}: {last_error}") from last_error


def read_rows(path: Path) -> int:
    """Count data rows in an existing part."""
    with path.open(encoding="utf-8", newline="") as handle:
        return max(sum(1 for _ in csv.reader(handle)) - 1, 0)


def fetch_month(label: str, where: str, out_dir: Path) -> int:
    """Download one month into part files; return its row count."""
    rows_in_month = 0
    offset = 0
    while True:
        part = out_dir / f"{label}_part{offset // PAGE:03d}.csv"
        if part.exists() and part.stat().st_size > 0:
            rows = read_rows(part)
            rows_in_month += rows
            offset += PAGE
            if rows < PAGE:
                break
            continue

        body = request_page(where, offset, PAGE)
        rows = list(csv.reader(io.StringIO(body)))
        if not rows:
            break
        header, data = rows[0], rows[1:]
        with part.open("w", encoding="utf-8", newline="") as handle:
            writer = csv.writer(handle)
            writer.writerow(header)
            writer.writerows(data)
        rows_in_month += len(data)
        offset += PAGE
        if len(data) < PAGE:
            break
    return rows_in_month


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--start", default="2024-11-01")
    parser.add_argument("--end", default=date.today().isoformat())
    parser.add_argument("--out", default="data/raw/nyc311")
    args = parser.parse_args()

    out_dir = Path(args.out)
    out_dir.mkdir(parents=True, exist_ok=True)
    start = date.fromisoformat(args.start)
    end = date.fromisoformat(args.end)
    fetched_at = datetime.now(UTC).isoformat(timespec="seconds")

    manifest: list[dict[str, object]] = []
    total = 0
    for label, where in month_windows(start, end):
        rows = fetch_month(label, where, out_dir)
        manifest.append({"month": label, "rows": rows})
        total += rows
        print(f"{label}: {rows:,} rows (running total {total:,})", flush=True)

    (out_dir / "manifest_fetch.json").write_text(
        json.dumps(
            {
                "start": args.start,
                "end": args.end,
                "fetched_at": fetched_at,
                "total": total,
                "months": manifest,
            },
            indent=2,
        ),
        encoding="utf-8",
    )
    print(f"done: {total:,} rows -> {out_dir / 'manifest_fetch.json'}")


if __name__ == "__main__":
    main()
