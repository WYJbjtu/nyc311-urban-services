# Run the verified bounded NYC loader

For the approved real 2025 campaign use the [campaign runbook](../docs/scale-execution.md), not repeated pilot commands. The instructions below are the historical pilot path.

**2025 scale preparation:** see the [count survey, capacity checks and stop conditions](../docs/scale-handoff.md). The record-page fetcher now charges its requested limit **before each network attempt** to the fixed private campaign ledger at `.local/scale-2025/acquisition.sqlite3`. This project already has an initialized ledger. A new installation needs the explicit one-time `uv run --locked python -m etl.acquisition_budget --init` before any authorized record acquisition. Never reinitialize a missing ledger mid-campaign. Aggregate queries and verified local replay do not consume record budget. The pilot population guard remains in place.

Read [design and trust boundaries](../docs/etl-design.md), [local results](../docs/member2-final-validation.md) and [spatial policy](../docs/spatial-data-validation.md) first. Use the root checkout, private `.env`, the verified `nyc311-platform/db` on `127.0.0.1:15439`, and the existing migration. Do not create/reset a database or start a second service. All examples below use **the existing local capture**; running the fetch again there verifies/reuses its evidence. A fresh capture observes a live source and is not a byte-for-byte recreation.

```sh
D=.local/m23/new-year
uv run --locked python -m etl.fetch_nyc311 --start 2024-12-31T18:00:00 --end 2025-01-01T06:00:00 --max-records 5000 --page-size 500 --out "$D"
# Land only (optional):
uv run --locked --env-file .env python -m etl.load_raw --dir "$D"
# Land + accept + DQ + verify idempotent replay; do not overwrite measured evidence.
uv run --locked --env-file .env python -m etl.validate_capture --dir "$D" --output .local/m23/check.json
uv run --locked --env-file .env python -m etl.run_dq --dir "$D" --output .local/m23/dq.json
```

`etl.run_etl --dir DIR` is the acceptance step alone; `finalize_stats` now delegates to capture-specific DQ. `etl.export_bench` is retired (no persistent redundant tables/precise CSV export). Never run the old whole-month commands. No concurrent fetchers into one directory. Do not share `.local`, the raw tables, manifest keys, coordinates or error-context dumps. If a required page is corrupt, stop, keep the evidence and explicitly re-fetch the authorized interval into a fresh directory under the same limits. See the handoff before any scale increase.
