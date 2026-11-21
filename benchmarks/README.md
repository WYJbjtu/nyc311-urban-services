# Member 3 benchmarks

This directory owns the six read-only application query contracts and the
reproducible performance measurements for the NYC 311 database.

## Query contracts

`query_contracts.py` defines the stable names, SQL, parameters, ordering, and
result semantics for:

1. request search with half-open time and optional equality filters;
2. agency/category volume counts;
3. median wall-clock close time with explicit eligibility counts;
4. reported borough volume counts;
5. PostGIS radius search in metres;
6. monthly request volume.

The SQL is read-only and uses psycopg named parameters. The same contracts can
be used by the future API layer after its response schema is agreed with
Member 4.

## Running a baseline

Use the project-local `.env`, database and Docker service. Do not set a generic
`DATABASE_URL`, `PGHOST`, or `POSTGRES_*` override.

```sh
uv run --locked --env-file .env python -m benchmarks.run_benchmark \
  --repetitions 5 \
  --output benchmarks/results/baseline.json
```

Run one contract by name with one or more `--query` flags:

```sh
uv run --locked --env-file .env python -m benchmarks.run_benchmark \
  --query q1_request_search \
  --query q5_radius_search
```

The runner captures PostgreSQL/PostGIS versions, accepted request count,
repeated timings, `EXPLAIN (ANALYZE, BUFFERS, FORMAT JSON)`, result counts, and
buffer reads/hits. It does not create tables, download data, or modify indexes.

## Storage measurements

```sh
uv run --locked --env-file .env python -m benchmarks.collect_storage \
  --output benchmarks/results/normalized-storage.json
```

The output separates heap/TOAST table bytes, index bytes, and total relation
bytes. Do not add `pg_indexes_size` to `pg_total_relation_size` a second time.
Report the four normalized relations together and, if approved, the equivalent
flat experimental relation separately.

## Measurement protocol

- Freeze one approved source snapshot and use deterministic nested cohorts, for
  example 1,000 and 5,000 accepted requests.
- Run the same parameter values, projection, ordering, and row set for every
  comparison.
- Run at least five repetitions; report median and range, not a single timing.
- Run `ANALYZE` after equivalent loads and keep planner defaults.
- Compare the installed indexes before adding any candidate index.
- Test one candidate index at a time and record its DDL, size, query plan, and
  write/load cost.
- Do not publish exact points or claim production spatial performance from the
  synthetic-point integration check.
- Do not commit bulk data or benchmark output containing raw records.
