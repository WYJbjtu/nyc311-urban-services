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

## Comparing layouts and indexes

Apply the reviewed migration and load an approved snapshot through Member 2's
workflow first. Choose source-local bounds that cover enough accepted rows and
an agency that matches some but not all requests in every selected tier. The
arguments below illustrate the interface. Adjust them to the actual snapshot.
Run from the repository root after the README's Compose ownership checks.

```sh
uv run --locked --env-file .env python -m benchmarks.compare_layouts --start 2025-01-01 --end 2025-02-01 --agency DOT --tier 1000 --tier 5000 --repetitions 5 --output .local/member3-comparison.json
```

This captures one repeatable-read snapshot and selects nested subsets ordered
by external request ID. Each tier copies the accepted records into a normalized
layout and a flat layout with the same retained attributes and comparable
time/spatial indexes. The flat layout repeats source and category labels and
the curated agency name. Its agency/category integrity relies on the source
projection, while the normalized layout enforces reference integrity.

For each case the runner compares ordered results before timing. It records
baseline and candidate-index plans on both layouts, plus table bytes, index
bytes, owned-sequence bytes, load time and a bounded fact-upsert probe. The
probe updates ingestion time on conflicting keys and runs after the read and
storage measurements. It runs once per configuration, with the candidate
first, so cache and rolled-back page changes can affect the second run.
Treat these values as indicative database write costs. Report full ETL
performance separately. All experimental DDL and writes target session-local
tables.

The comparison measures warm runs with alternating layout order. The candidate
phase follows baseline. Plans on temporary relations report local buffers and
can differ from permanent-table plans, including parallel-query eligibility.
Explain server execution time and client-side timing separately. Document CPU
and container resource limits alongside the JSON when presenting results.

Enable `--radius LON LAT METRES` only for an approved point cohort and query
location. Reports include query parameters and plan predicates, so keep raw
JSON local and share aggregate tables. A missing point cohort is explicitly
marked unavailable. The integration suite uses synthetic points for correctness.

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
- Review the selective and broad agency cases together with the unfiltered
  control. Record the measured selectivity and whether the planner used the index.
- Do not publish exact points or claim production spatial performance from the
  synthetic-point integration check.
- Do not commit bulk data or benchmark output containing raw records.

## Report and presentation handoff

Use [the report template](report.md) for measured results and the Member 3
section of the presentation. Give Member 4 the SQL result columns and parameter
names in `query_contracts.py`. Request pagination uses the final row's
`created_at` and `request_id` together. Radius pagination uses the exact returned
distance and request ID. Keep filters unchanged across pages.
