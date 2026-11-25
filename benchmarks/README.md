# CityQuery local experiments

For the accepted 2025 scale cohorts use [`benchmarks.scale` and the campaign runbook](../docs/scale-execution.md). The commands below target the original 5k population and deliberately refuse a changed digest.

See [measured tables](report.md), [method, representative plans and limitations](../docs/member3-performance-evaluation.md), [v1 API](../docs/api-contract.md) and [reproduction handoff](../docs/final-data-handoff.md). `query_contracts.py` remains the unchanged SQL authority for q1 search, q2 agency/category, q3 eligible median, q4 reported area/board, q5 local radius and q6 monthly counts. Benchmarks never justify changing a contract to improve timings.

Use the verified loopback Compose owner and private `.env`. To repeat the frozen evidence from the retained **accepted local** dataset (write output under `.local`, not over the measured report):

```sh
uv run --locked --env-file .env python -m benchmarks.freeze --dir .local/m23/new-year --acceptance docs/evidence/ingestion.json --tier 1000 --tier 5000 --agency DOT --broad-agency NYPD --local-radius --output .local/m23/performance-repeat.json
uv run --locked --env-file .env python -m benchmarks.api_check --acceptance docs/evidence/ingestion.json --output .local/m23/api-repeat.json
```

`freeze` verifies capture DQ and population digest before measuring on a repeatable-read snapshot. `compare_layouts.py` constructs nested, matched `pg_temp` layouts, verifies independent and flat/normalized answers before warm trials, measures storage and candidate-index reads, then rebuilds clean temporary layouts for matched write trials. The optional broad-agency case is labelled. No permanent candidate DDL. No need for the former `etl.export_bench` persistent tables/CSV. `summary.py` emits compact evidence with timings/units and allowlisted plan fields only. The acquisition, temporary comparison and reference oracle are intentionally budgeted for the bounded cohort, **not** a turnkey 3M job.

`run_benchmark.py` remains a separate read-only application-layout runner. Default runs are nonspatial; q5 is refused there because it emits plan predicates. Keep any raw EXPLAIN private locally. For approved local spatial tests use the redacted comparison path; don't put exact locations in public reports or enable public radius search. `collect_storage.py` reports four normalized relations including per-relation main heap, TOAST (already included in table bytes), index and total, with sequences separate. Temporary tables/local buffers and warmed serial sessions differ from permanent, concurrent workloads. Never force a planner decision to manufacture a win.
