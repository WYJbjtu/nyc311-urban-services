# CityQuery data and evidence handoff

**Current campaign:** [execution and reproducibility](scale-execution.md), [Member 2 results](member2-final-validation.md), [Member 3 results](member3-performance-evaluation.md). This page's 5,000-row counts are historical.

**Later status:** [2025 scale preflight and handoff](scale-handoff.md). Keep this page as the original pilot execution record; the authorized local checkpoint and storage policy postdate it.

**The local application is loaded.** It serves 5,000 actual NYC requests, not 7.8M, from a deliberately bounded, truncated New Year interval. This supersedes the earlier Member 4 empty-database observations without changing the API/React contracts. No synthetic records in `nyc311`. Do not treat partial bucket counts (Dec 3,406 / Jan 1,594) as full-month volumes.

| Evidence | Meaning |
|---|---|
| [M2 validation](member2-final-validation.md) / [ingestion JSON](evidence/ingestion.json) | Source/mapping/capture IDs, original manifest hash, byte/row/time budgets, dispositions, date and borough coverage, DQ, replay and application sizes |
| [Spatial validation](spatial-data-validation.md) | WGS84 evidence, dual-representation check and local-only policy |
| [M3 evaluation](member3-performance-evaluation.md) / [tables](../benchmarks/report.md) / [performance JSON](evidence/performance.json) | Real nested 1k/5k cohorts, matched normalized/flat baseline/candidate, redacted plans, storage/read/write results and units |
| [API checks](evidence/api.json) | Current fact digest, HTTP results, measured ASGI client median/range; no request payloads |
| [Initial status](evidence/initial-git-status.txt) / [final status](evidence/final-git-status.txt) | Exact porcelain file inventories, including pre-existing untracked M4 sources and local Compose override. No staged changes or commit. |

## API verification

Actual FastAPI ASGI handlers/lifespan, real verified read pool and real accepted database, not a mock or external network latency test. One discarded warm-up then five calls per endpoint. Compared ready state, exact metadata/freshness, full agency/category dictionaries, ordered q1 IDs/fields, allowlisted detail, and all four reports with independent accepted-data results. All HTTP 200, parity passed. No timeout observed or relaxed. Public q5 remains disabled even though authorized local analytical points now exist.

| Endpoint (`/api/v1`) | Median client ms | Result |
|---|---:|---|
| `/ready` | 1.79 | reachable / available / loaded |
| `/dataset` | 2.20 | accepted_count 5000, observed bounds and clocks matched SQL |
| `/agencies`, `/categories` | 1.84 / 1.81 | 12 / 91 actual dictionary values |
| `/requests`, `/requests/{id}` | 2.94 / 1.91 | 100 DOT rows in contract order / matching detail |
| `/analytics/agency-category` | 3.15 | 92 groups |
| `/analytics/closure-duration` | 6.78 | 91 category groups, checked exclusions and median |
| `/analytics/boroughs` | 2.44 | 6 reported area labels |
| `/analytics/monthly-volume` | 2.49 | 2 partial months |

## Reproduce without resetting or expanding the project

Use the project's healthy `nyc311-platform/db`, existing Alpine override and `.env`. Check listener/labels/volume first per root README. These commands run from the repository root. The retained private capture is already loaded: verification needs neither a new download nor new production inserts. Use a new local report path, not the historical evidence filename.

```sh
uv sync --locked
D=.local/m23/new-year
# Verify/reuse the original capture. A new empty directory means a NEW live observation.
uv run --locked python -m etl.fetch_nyc311 --start 2024-12-31T18:00:00 --end 2025-01-01T06:00:00 --max-records 5000 --page-size 500 --out "$D"
uv run --locked --env-file .env python -m etl.validate_capture --dir "$D" --output .local/m23/check.json
uv run --locked --env-file .env python -m etl.run_dq --dir "$D" --output .local/m23/dq.json
uv run --locked --env-file .env python -m benchmarks.freeze --dir "$D" --acceptance docs/evidence/ingestion.json --tier 1000 --tier 5000 --agency DOT --broad-agency NYPD --local-radius --output .local/m23/performance-repeat.json
uv run --locked --env-file .env python -m benchmarks.api_check --acceptance docs/evidence/ingestion.json --output .local/m23/api-repeat.json
uv run --locked --env-file .env alembic current
uv run --locked --env-file .env alembic check
uv run --locked ruff check . && uv run --locked ruff format --check .
uv run --locked pytest
NYC311_TEST_DB=1 uv run --locked --env-file .env pytest
npm --prefix frontend ci && npm --prefix frontend test && npm --prefix frontend run build
git diff --check
```

On a different authorized empty installation: **first** pass regression tests and rehearse the new capture in a newly created ownership-guarded disposable database. `validate_capture` performs landing/acceptance and measures DQ/replay, so do not point it at an unrelated target. A fresh capture requires its **own** validation artifact and new population digest, not the historical fingerprint. Install no candidate indexes. Prefer full date intervals within the cap. For larger deployment obtain new bulk-storage approval/retention policy, not a loop around the cap.

## Change boundary and validation

Same branch `feature/m4-backend-api`, HEAD `40d0ec34ef686fe234c3601180faf319b1c165c2`; no new commits/remote changes by this task. Preserve previous M4 changes as a separate review unit. The M2/M3-only paths are:

- `etl/{README.md,config.py,export_bench.py,fetch_nyc311.py,finalize_stats.py,load_raw.py,mapping.py,run_dq.py,run_etl.py,transforms.py,validate_capture.py}` and `etl/sql/{02_stg.sql,03b_agencies.sql,03c_categories.sql,03d_requests.sql,05_population.sql}`.
- `benchmarks/{README.md,api_check.py,collect_storage.py,compare_layouts.py,freeze.py,parity.py,report.md,run_benchmark.py,summary.py}`. **No change** to `query_contracts.py` or candidate DDL.
- `tests/{test_acceptance.py,test_capture.py,test_evidence.py}`.
- `docs/{etl-design.md,etl-handoff.md,final-data-handoff.md,integration-review.md,member2-final-validation.md,member3-performance-evaluation.md,spatial-data-validation.md}`; `docs/evidence/{api.json,ingestion.json,performance.json,initial-git-status.txt,final-git-status.txt}`. Original integration review preserved with a dated status note.

Validation: locked Python sync, Ruff lint and format passed. **72 offline passed, 12 DB tests skipped by default; 84 passed with DB opt-in**. Includes injected raw/dimension/fact/checkpoint failures and restart, stale/portal/equal-time/malformed refresh tests, schema migration cycle, query parity and existing API tests. Frontend clean install, **12 tests**, strict TS and Vite production build passed. No frontend feature changes. Alembic current = head and check = no new operations; no edits to the frozen migration. No abandoned UUID scratch database or persistent public candidate index. No Docker/WSL settings changed. No modified unrelated database, port, container or service.

**Remaining work:** 100k/1M/3M and any 7.8M reproduction are **not executed**; project rules prohibit bulk data storage. No claim of production scale, source snapshot isolation, full temporal coverage, arbitrary publisher refresh safety or public location clearance. Retain the existing indexes, keep real coordinates private, review the storage policy and scaled streaming/locking plan before another ingestion tier.
