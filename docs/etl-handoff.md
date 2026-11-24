# ETL hand-off — Member 2

Scope: ingestion, staging, dictionary resolution, fact upsert, data-quality checks
and benchmark export. Member 1 owns the schema migration; Member 3 owns query
contracts, candidate indexes and measured benchmarks; Member 4 owns the API.

## What is delivered

| Path | Content |
| --- | --- |
| `etl/fetch_nyc311.py` | resumable monthly download into `data/raw/nyc311` |
| `etl/load_raw.py` | idempotent `COPY` into `raw.nyc311_raw` |
| `etl/run_etl.py` | staging + seeds + fact upsert; writes `etl.load_runs` |
| `etl/finalize_stats.py` | single-pass statistics into `etl/reports/etl_stats.json` |
| `etl/run_dq.py` | twelve checks into `etl/reports/dq_results.json` and a Markdown report |
| `etl/export_bench.py` | `bench.sr_<n>` and `bench.flat_<n>` tiers for Member 3 |
| `etl/sql/` | staging, seed, dictionary resolution, fact upsert, analyze |
| `etl/transforms.py` | pure parsing rules covered by `tests/test_etl_rules.py` |

## Reference results

| Metric | Value |
| --- | ---: |
| Window | 2024-11-01 → 2026-11-21 |
| Raw / staging / loaded rows | 7,828,661 / 7,828,661 / 7,828,661 |
| Dimensions | 16 agencies, 204 categories |
| Table size | 3,536 MB (heap 2,130 + indexes 1,406) |
| Error-level checks | 7/7 pass |
| Info-level findings | 136,638 null positions, 2,491 closed-before-created, 9,472 `Closed` without a date, 25,579 non-`Closed` with a date, 9 malformed ZIPs, 7 status values |

## Interfaces

- **Member 1:** the loader never creates schema; run `alembic upgrade head` first.
  The `dataset_url` seed matches the migration (`https://data.cityofnewyork.us/d/erm2-nwe9`).
- **Member 3:** benchmark tiers are deterministic by `md5(external_request_id)`;
  `etl/reports/bench_summary.json` records rows, time range and coverage per tier.
  Indexes are not installed by the loader.
- **Member 4:** the fact table plus `agencies` / `categories` is query-ready after
  `etl.run_dq` reports no error-level failure.

## Known limitations

1. `source_row_updated_at` stays null until the loader switches to the Socrata API
   with `:updated_at`; the CSV export does not carry it.
2. `created_at` keeps source wall time; cross-city comparison needs a separate
   timezone policy agreed with Member 1.
3. The reference run covers two years (~7.8M rows), not the full 23.2M-row dataset.
4. Benchmark tiers are deterministic pseudo-random samples, not stratified samples;
   their coverage is recorded in `bench_summary.json`.

## Verify

```sh
uv run --locked pytest -m "not integration"
uv run --locked ruff check .
uv run --locked ruff format --check .
```
