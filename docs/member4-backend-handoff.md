# Member 4 backend handoff — accepted edition

The application reads the verified **3,022,059-fact** single-feed edition. The [current API contract](api-contract.md) documents the shared cohort, facets, reports, regional profiles, extended search/allowlisted detail and evidence projection. `backend/app/services/cohorts.py` emits only reviewed active predicates; `atlas.py` performs aggregation and coverage reconciliation. The reader keeps repeatable-read, read-only, a four-connection pool and the five-second statement timeout. Planning is transaction-locally parameter-aware; see [performance diagnosis](application-query-performance.md). No schema change, point endpoint, ETL on startup, or live benchmarking endpoint. Run checks from [final integration validation](final-integration-validation.md).

## Historical Member 4A record (before ingestion)

The status, row counts, interface gaps and release checklist **below** describe the original foundation only.

**Status:** ready for local nonspatial client integration, not a public deployment. [API contract, types and examples](api-contract.md) · [audit, ETL reproductions and owner actions](integration-review.md). At handoff `nyc311` has exactly **0** requests. Do not confuse it with Member 2's reported reference run, or label synthetic tests as production rows/benchmark results.

## Run

From the repository root use the README's Docker/port checks and the existing `.env` and Alpine override. Only the approved endpoint `127.0.0.1:15439/nyc311` is supported by this local API. Do not change Docker context/Compose target, probe another port, start a different PostgreSQL, or point it to a scratch DB. No startup migration or load. With port 8000 verified free:

```sh
uv sync --locked
uv run --locked --env-file .env uvicorn backend.app.main:app --host 127.0.0.1 --port 8000 --no-access-log
# In another terminal:
curl -sS http://127.0.0.1:8000/health
curl -sS http://127.0.0.1:8000/api/v1/ready
curl -sS http://127.0.0.1:8000/api/v1/dataset
curl -sS 'http://127.0.0.1:8000/api/v1/requests?start=2025-01-01&end=2025-02-01&limit=20'
```

Use one worker. Keep access logs off (query strings contain filters/tokens); don't enable SQL echo/parameter tracing or log `.env`. Stop the API with Ctrl+C. If the DB is unavailable, liveness still works. Fix the project configuration/availability rather than populating fake records; restart the API after changing its configuration.

## Interfaces and ownership

| Path | Responsibility |
|---|---|
| `backend/app/db/config.py` (unchanged), `migration_target.py`, `reader.py` | Reuse the project URL and the same local Docker owner/volume/publication and system-ID verification as migrations. Only change to the migration helper is extracting `project_cluster(port)` for reuse; the revision itself is untouched. New physical API connections are refused before dialing an unowned publication and checked against the expected cluster/role/DB before serving data. No generic `DATABASE_URL`, libpq/Compose target override or fallback. |
| `backend/app/main.py`, `api/v1.py` | Lifespan owns a lazy SQLAlchemy/psycopg pool; missing local config does not disable `/health`. Sync handlers borrow one transaction, no import-time connections or per-request engine creation. Pool 4 per process, no overflow, 2 s pool wait, pre-ping, 3 s driver connect timeout. Local Docker ownership checks have their own subprocess timeouts. |
| `db/reader.py` | Connections start read-only, repeatable-read, 5 s **per statement**, controlled search path, UTC for provenance instants. Per-read schema and single-feed check in the same transaction as the result. Context manager rolls back on exceptions and returns connections, shutdown disposes the pool. DB parameters hidden; failures become sanitized 503s. No DDL, raw-table reads or dynamic client-specified SQL. The local init role has more privileges than the API needs: these transaction settings are **not** deployment authorization. |
| `schemas/query.py`, `schemas/responses.py` | Strict query envelope, bounded source-local interval, exact optional filters, allowlisted wire shapes (including nullable labels and string IDs). `services/cursors.py` signs both keyset components with the search scope; one process-local key, invalidated on restart. |
| `services/queries.py` + `benchmarks/query_contracts.py` (unchanged) | Import `contracts_by_name()` and execute `QueryContract.sql` with named `exec_driver_sql` binds. All parameter keys must match the shared dictionary; the sample values are never implicit API inputs. q1 uses a one-row lookahead; q2/q3/q4/q6 add only a bound final result budget; q6 additionally labels partial window months. q5 only internal first page, bounded centre/radius/window. Metadata/detail/dictionaries have separate allowlisted SQL since M3 has no contract for those. |
| `tests/conftest.py`, `test_api.py`, `test_api_database.py`, `test_schema_database.py` | Shared existing M1 UUID scratch lifecycle, opt-in only. New fixtures override the DB name **in test code only** before pool creation, not through any app setting. They use the same cluster checks and read pool as the app. No API endpoint can select a database. |

M3 remains the SQL semantics owner: coordinate any change in projection, parameter names, sort or null/cohort rules here first. Update both ordered-result equivalence tests and the wire contract before changing client expectations; do not fork the six SQL strings. The standalone benchmark scripts are not runtime dependencies of the API (only the definition module is imported).

## Validation record

| Check | Actual result |
|---|---|
| Dependencies | Python 3.12.16, `uv sync --locked` (33 resolved, 30 installed packages checked). No dependency or lockfile changes. |
| Default `uv run --locked pytest` | **58 passed, 7 skipped** (opt-in DB tests). |
| `NYC311_TEST_DB=1 uv run --locked --env-file .env pytest` | **65 passed**, including all seven integration tests. One existing SQLAlchemy deprecation warning in `benchmarks/compare_layouts.py:299`, no failed/skipped test in this run. |
| `uv run --locked ruff check .` / `ruff format --check .` | Passed / 58 Python files already formatted. |
| `npm --prefix frontend ci` / `npm --prefix frontend run build` | Clean install and TypeScript/Vite build passed with Node 24.21.0/npm 11.19.0. Frontend sources unchanged. |

Covered refusal/timeout policy and failed statement cleanup (read-only write rejected), reachable-without-schema, empty vs loaded, unapproved extra feed, tied timestamps, malformed/mismatched cursors, combined filters, limits, invalid dates, null dimensions, missing detail, grouped results and closure exclusions, 500-group truncation, dictionary continuation, and synthetic radius parity/ties. Tests assert the configured statement timeout; these are not latency or saturation benchmarks. Query/HTTP parity checks use small synthetic fixtures in disposable databases. Actual application smoke: `/health` ok, `/ready` reachable/available/empty, dataset count 0/null times, lookup/search/closure empty.

## Before React / release

1. In the **next** frontend change, extend Vite's existing `/health` proxy to `/api/v1` and use relative paths, never a database URL. Keep process liveness separate from dependency errors/empty data. Read the metadata only when needed. Show no map/radius controls.
2. Build filters from paged lookups. Carry source times as strings; format without timezone conversion. Reset the cursor on any filter, interval or page-size change, and handle 422 after a restart. Use null-aware labels, nullable medians/denominators and partial/truncated report indicators. Do not interpret missing buckets as zero.
3. Real demo data requires M2 remediation and independent acceptance of a bounded, minimized snapshot. M1/data steward own CRS/disclosure sign-off. M3 still needs an approved frozen cohort and actual measurements. Do not install experimental indexes to solve unmeasured API latency.
4. Before any non-local/multiworker deployment: least-privilege DB role and separate target attestation (don't expose the Docker socket), access controls/rate limiting, privacy review, managed cursor signing key/rotation, and metadata/report budgets tested on approved data. An exact count or broad median can legitimately time out; don't substitute estimates without a new contract.

No frontend implementation, commit, push, schema change or bulk acquisition is included in this handoff.
