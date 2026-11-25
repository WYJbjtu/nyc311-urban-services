# 2025 scale preflight — historical pre-acquisition record

**Subsequent campaign:** see the [execution and reproduction runbook](scale-execution.md) and updated Member 2/3 reports. Counts and blockers below describe the earlier preflight, not the current database.

**Decision:** January through October 2025 is the selected source interval. **Accepted population is still the original 5,000**, from two *partial* calendar days. No complete month has been ingested, no new request records were downloaded and no large-tier benchmark was run. The count survey passed; disk exhaustion, a failed large ingest or a 5-second query timeout were **not** the reasons for stopping. The repository storage policy was updated as authorized, but the working agreement supplied to the already-running session still prohibited bulk storage. Start acquisition only in a session governed by the updated agreement and with the interval gates below in place.

| Artifact (aggregate only) | Interpretation |
|---|---|
| [2025 month plan](evidence/scale-month-plan.json) | Exact official SoQL queries, observation time, 12 monthly source counts, selected half-open interval, recount and source diversity. Not accepted facts. |
| [Scale preflight](evidence/scale-preflight.json) | Actual project/host capacity, accepted pilot overlap, pilot day/month/agency/borough/category distributions, durable checkpoints, zero charged page attempts and explicit unmeasured tiers. |
| [Pilot API scope verification](evidence/pilot-scope-preflight.json) | Additional 5k regression checks only. Per-route client medians/ranges, result and matching counts. No returned search records. |
| Original [ingestion](evidence/ingestion.json), [layout comparison](evidence/performance.json), [API run](evidence/api.json) | Unchanged historical pilot. No large-tier storage, timing, quality or index conclusions can be derived from it. |

## Inventory and checkpoint

Initial branch `feature/m4-backend-api`, HEAD `40d0ec3`; exactly 31 modified tracked and 49 untracked, none staged. Reviewed staged path/size/type inventory, full diff for credential-bearing URLs, private keys, configured secret values and matching pilot IDs/coordinate literals; reviewed the aggregate plan-node keys. The package lock, font notices, test fixtures, source, docs and redacted aggregate evidence belonged in the checkpoint. The override was untracked **and not ignored** at the start: retained it on disk and added an ignore rule. `.env`, `.local/` (including raw CSV/manifests and private logs), pgdata/dumps, dependency caches and build outputs are not in the commit. The blanket CSV/JSONL exception under `data/sample/` has also been removed from the working tree; review future fixtures by name. Ignore rules cannot sanitize arbitrary text pasted into a source file: review content before staging.

Authorized **local** checkpoint `f28b4769d34eb8ac0f65ca6eff4774b02b58e530` (81 paths). No push, merge, new remote branch or second commit. Preparatory changes after checkpoint remain for review. Original pilot artifact SHA-256s: ingestion `a431cbb308fc8f7e04bf6d78d3e6d510de23ce7fc4e414fd6e70dc6e77de4ef9`, performance `362dcfc8b04d7962526e57dd2d724d284c7046699b3a1e21431ddd04a3a7cc87`, API `2f7cbaedd00be42b7c9a0630145c742c664032fdcb181f1187351fda775265ad`.

## Source selection and overlap

`etl.plan_months` uses aggregate-only GETs against the official `erm2-nwe9` projection, checking every calendar month in 2025. Among **contiguous whole months** fitting the ceiling, minimize the distance to 3M; prefer more months then earlier start on ties. `[2025-01-01, 2025-11-01)` source wall time: **3,018,653** by monthly sum and by independent interval count. All five boroughs present: Brooklyn 896,314, Queens 739,122, Bronx 665,832, Manhattan 601,745 and Staten Island 113,459; those are not the full set of possible reported labels. **15** distinct nonnull agency codes and **193** categories. Queries are separate live reads, not a publisher transaction. A matching recount cannot detect offsetting inserts/deletes or changes to payloads.

The verified application already has **1,594** January 1 facts within the proposed dates and **3,406** December 31 facts outside. This is *date overlap*, not proof that every one of those keys will recur unchanged in a future capture. Retain all 5,000, upsert by `(source_id,external_request_id)`, and reconcile unique accepted keys and dispositions before treating any month as covered. Do not add source counts to the 5,000; do not include the partial December prefix in a complete-month chart. 481,347 record attempts of planning margin remain **above the estimated** source count; the actual cumulative ceiling remains 3,500,000, including retry reservations.

## Capacity (not a measured 3M footprint)

Re-attested the single local `nyc311-platform/db` service, `nyc311-platform_pgdata`, `127.0.0.1:15439`, `nyc311`, role/cluster identity, PostgreSQL 16.16 and PostGIS 3.7.0. WSL ~13.5 GiB RAM available of 15.6 GiB, 8 GiB swap free; Docker engine 8 CPUs/15.6 GiB with no additional container limits. About 925 GiB free on the WSL filesystem and 951 GiB on the volume filesystem. Windows C/D/E/F free: ~280/66/366/62 GiB. Do **not** sum the virtual filesystem/volume and host capacities. Capacity check used the least free of the inspected host drives. PG database 24,787,991 bytes at inspection, WAL directory 50,331,648 bytes, default temp tablespace on pgdata, cumulative database temp bytes 0. The default server temp limit is unlimited; that is not a benchmark budget.

For orientation, applying **only** the pilot per-row ratios to the planned source count gives ~0.93 GiB minimized CSV, 2.60 GiB ETL tables/indexes, 1.41 GiB normalized tables/indexes and 3.18 GiB for the pair of indexed temp layouts *before* the cohort/workfiles. These are not measurements or guarantees; fixed costs, TOAST, new categories, churn, WAL retention, temporary relation growth and spill may change materially.

| Peak planning allowance | GiB |
|---|---:|
| Private source files | 2 |
| Raw ledger, staging and dispositions | 6 |
| Application relations and indexes | 3 |
| WAL growth | 6 |
| Index construction workspace | 2 |
| One matched cohort/layout pair | 8 |
| PG workfiles | 4 |
| Additional free headroom | 12 |
| **Conservative initial free-space gate** | **43** |

Initial capacity screen passed. **Operational stops required before bulk enablement:** run only one reader/writer campaign and one benchmark tier at a time, never concurrently. Recheck physical and virtual free storage and memory before each interval/tier; stop if remaining allowances + 12 GiB cannot fit, available RAM <4 GiB, or actual category consumption exceeds its allowance. Stop on port/volume/role drift, inability to measure the host, WAL >6 GiB, sustained swap growth, timeout, checksum discrepancy, incomplete checkpoint, source drift or any DQ error. Set and verify a session-local workfile ceiling and lock/statement deadlines; temp-file limits do **not** cap explicit temp table bytes. Do not change global settings. The existing API statement timeout remains 5 seconds. These are release/stop conditions, not a claim a large writer has been operated under them.

## Implementation and remaining release gates

- **Acquisition budget:** the record-page path reserves its requested limit in a single fixed private SQLite ledger with a synchronous transaction *before each attempt*, including retries. An interrupted request stays charged. No reset on restart; missing/corrupt/exhausted ledger stops the request. The ledger is initialized and currently at **0/3,500,000**. Keep it with all campaign checkpoints; recreating it to obtain fresh allowance is not permitted. This does not authorize other download paths.
- **Reconciliation and memory:** public fact and benchmark cohort digests use ordered per-row hashes from a server-side cursor (1,024 batch), not `string_agg` of the population or a client-buffered full result. The observed pilot population and cohort digests match the frozen artifacts exactly. The parity oracle now computes grouped counts, independently ranked middle-value median, keyset pages and full-distance membership in PostgreSQL. At most 10,000 result groups are accepted by the verifier; a larger result fails rather than silently truncating. Scratch tests check >one digest batch, empty set, nested hashes, null/tie/closure/spatial contracts and budget failure before retry.
- **Benchmark preparation:** optional `--selection cityquery-hash-v1` ranks by a versioned hash of the external key, with exact key tie break; smaller samples are deterministic prefixes *of hash order*, not chronological prefixes. Legacy selection remains the default for pilot reproducibility. Fresh write trials now also time the initial matched layout inserts with indexes already present (separate from building an index on populated tables). No 100k/1M/3M results, timeouts or index decision at scale. Temporary relations use local buffers and may not use parallel scans like permanent tables. **Retain installed indexes**; zero public candidate indexes at final inspection.
- **Not ready to start the writer:** the bounded pilot writer and benchmark admission limits have deliberately **not** been lifted. Next implement/test an opt-in campaign admission path that verifies the same plan, ledger, pilot identity and resource limits on every resume. Schedule disjoint bounded subintervals (split dense days rather than truncate a month); persist raw and fact checkpoints, record reserved/received rows and before/after source counts. Reconcile per-page hashes/typed payloads as today, then one population check per completed interval rather than repeatedly scanning the whole table per page. Stop/hold on count drift or unaccounted dispositions. A completed month requires all its subintervals and explicit DQ evidence; record conflicts, stale records and legitimate missing values separately. No global watermark, authoritative delete or lossless CDC is implied. Do **not** run a loop of pilot commands or simply raise `MAX_ROWS`.
- **Actual API behavior:** pilot-only ASGI/real DB checks (one warmup + five measurements) matched independent results: DOT search pages **100 + 19** without duplicate IDs, detail, both dictionaries, all four reports, Bronx board grouping (13 boards; 2,324 matches), popular/uncommon category trends (2,601/1 matches), one-hour closure window (591 matches). All 200. See JSON for per-route latency/range. A cursor's presence and truncation flags are checked as well as ordered rows. No validation of a *long* complete-month range against real accepted facts yet. No new frontend features: readiness, dataset metadata and bounded citywide controls can use the pilot. No new complete-month analytics, borough-ranked facets, location drilldown, or large-scale Database Lab timings are available.

## Reproduction (no request downloads)

From repo root after the usual Compose ownership check. Preserve the measured JSON; use new ignored output names. The **pre-acquisition** capacity check intentionally refuses a changed pilot or a nonzero record budget. The ledger initialization step is already done on this installation. The count survey reads only aggregates; it may produce different estimates later.

```sh
uv sync --locked
uv run --locked python -m etl.plan_months --output .local/scale/plan-repeat.json
uv run --locked --env-file .env python -m etl.scale_preflight --plan .local/scale/plan-repeat.json --output .local/scale/capacity-repeat.json
uv run --locked --env-file .env python -m etl.run_dq --dir .local/m23/new-year --output .local/scale/dq-repeat.json
uv run --locked --env-file .env python -m benchmarks.api_check --acceptance docs/evidence/ingestion.json --output .local/scale/api-repeat.json
uv run --locked pytest
NYC311_TEST_DB=1 uv run --locked --env-file .env pytest
uv run --locked ruff check . && uv run --locked ruff format --check .
uv run --locked --env-file .env alembic current && uv run --locked --env-file .env alembic check
npm --prefix frontend ci && npm --prefix frontend test && npm --prefix frontend run build
```

Validation: locked sync, lint/format, **74 passed/13 opted out** by default; **87 passed** with guarded DB integration. Frontend clean install, **12 tests**, strict TypeScript/build passed. Pilot capture DQ passed; no new ingestion, source mutation, persistent experimental table/index, abandoned scratch DB, application migration or frontend change. Alembic current = `0001_nyc311_snapshot (head)` and check clean.
