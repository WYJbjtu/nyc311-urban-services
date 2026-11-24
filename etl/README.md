# ETL — NYC 311 ingestion and cleaning (Member 2)

Raw CSV parts → `raw.nyc311_raw` (all text, with provenance) → `stg.nyc311_clean`
(typed, flagged) → `service_requests` (upserted on the source-scoped key).

## Setup

Use the project's own database and `.env`; do not set `DATABASE_URL`, `PGHOST`
or `POSTGRES_*`.

```sh
uv sync --locked
uv run --locked python scripts/init_env.py
docker compose up -d --wait --wait-timeout 120 db
uv run --locked --env-file .env alembic upgrade head
```

## Run

```sh
uv run --locked --env-file .env python -m etl.fetch_nyc311 --start 2024-11-01
uv run --locked --env-file .env python -m etl.load_raw
uv run --locked --env-file .env python -m etl.run_etl --mapping-version 0001_nyc311_snapshot+etl-1.0.0
uv run --locked --env-file .env python -m etl.finalize_stats
uv run --locked --env-file .env python -m etl.run_dq
uv run --locked --env-file .env python -m etl.export_bench
```

Raw data lands in `data/raw/nyc311` and is ignored by git (`.gitignore` keeps only
`data/sample`). Reports are written to `etl/reports/`.

## Files

| File | Purpose |
| --- | --- |
| `fetch_nyc311.py` | monthly paginated download, retries, resumable |
| `load_raw.py` | `COPY` into `raw.nyc311_raw`, idempotent per part, fetch instant kept |
| `run_etl.py` | staging + dimension resolution + fact upsert; writes `etl.load_runs` |
| `finalize_stats.py` | single-pass statistics for the load manifest |
| `run_dq.py` | twelve data-quality checks (error vs info) |
| `export_bench.py` | deterministic 100k/1M/3M tiers for Member 3 |
| `sql/` | staging, seed, agency/category resolution, fact upsert, analyze |
| `transforms.py` | pure parsing rules mirrored by unit tests |

## Notes

- Business timestamps stay floating wall times (`timestamp without time zone`).
- `source_observed_at` is the fetch instant of the part (file mtime), not the load time.
- Invalid coordinates leave `position` null; they are counted, never replaced by `(0,0)`.
- Indexes are owned by the migration and Member 3's candidate-index trials; the
  loader only runs `ANALYZE`.
