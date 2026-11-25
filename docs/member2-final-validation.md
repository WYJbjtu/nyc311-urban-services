# Member 2 final validation — real acceptance

## Completed 2025 campaign (v1)

**Ten complete calendar months accepted; no partial campaign month.** [Aggregate evidence](evidence/scale-ingestion-v1.json) · [commands, admission and recovery](scale-execution.md). The application contains **3,022,059 distinct source-scoped requests**, including all 5,000 original pilot keys. Within `[2025-01-01, 2025-11-01)` there are **3,018,653**; December 2024 still has only the partial 3,406 and is not a complete-month comparison. These are measured facts, not the earlier estimate.

| 2025 month | Source before = after = distinct keys = captured = dispositions | Charged record allowance |
|---|---:|---:|
| January | 348,241 | 390,241 |
| February | 255,420 | 267,420 |
| March | 281,284 | 377,284 |
| April | 272,600 | 302,600 |
| May | 295,109 | 325,109 |
| June | 306,489 | 336,978 |
| July | 315,940 | 423,940 |
| August | 304,091 | 334,091 |
| September | 302,782 | 314,782 |
| October | 336,697 | 354,697 |
| **Total** | **3,018,653** | **3,427,142** |

- **Acquisition:** 509 retained SHA-256-verified pages, 996,733,988 CSV bytes. 578 charged page attempts; 408,489 more records reserved than retained. **72,858 of 3,500,000 remain**, not a new allowance to spend. Source observation clocks span `2026-11-24T05:36:05Z` to `07:23:54Z` (local run clock, **not** creation dates). Five transport stops across March and July, including HTTP 503 and a timeout. Recovery kept the charged attempts, verified earlier months/files and continued from the last saved keyset. No detected source-count change; tail counts zero. This cannot prove absence of payload changes or offsetting upstream edits.
- **Acceptance:** 3,017,059 inserts; January's 1,594 overlapping keys updated in place. **Zero** rejected, held, duplicate, conflicting, stale or unaccounted rows. Every month passed file/raw/payload/decision/population checks with zero critical DQ errors. Monthly original observation ranges, manifest hashes, pre/post source observations, population digests, and resource samples are in the evidence. Final ordered fact digest `9767c5876521e37918c8ccc4ec73224f`.
- **Quality findings, not loader errors:** Of 3,022,059 facts, 44,103 lack a verified point; none of the campaign's mapped pairs was outside the rough NYC QA box. No missing category, agency, creation time or borough; 2,182 report `Unspecified`. 6,021 Closed without a close date, 3,006 non-Closed with a close date, 779 negative durations. Keep source values and the specified closure exclusions. 15 agency codes, 193 categories. No public point disclosure or radius endpoint.
- **Measured resources:** At post-ingest inspection: DB **4,261,493,783 bytes**, ETL relations incl. indexes **2,875,293,696**, normalized tables + indexes **1,367,965,696**, WAL directory **1,073,741,824** (not cumulative WAL generated). Smallest retained ingestion sample: host available RAM 14,679,154,688 bytes; swap free 8,589,934,592 throughout these samples. Minimum physical-drive free 66,256,109,568; volume free ≥1,015,767,797,760. These are distinct capacity measures, not additive, continuous peaks or process RSS. No raised server limits, alternate database, volume reset or permanent candidate index.

## Historical 5k pilot (unchanged measurements)

**Scale follow-up (separate from this pilot):** [2025 cohort selection, overlap, capacity and execution status](scale-handoff.md). The repository now permits budgeted local storage. No new request rows were acquired in that preflight; the pilot measurements and raw provenance below are unchanged.

**Gate passed for the bounded capture, not for bulk operation.** The API now has **5,000 real accepted requests**. They are neither the earlier synthetic fixtures nor the historical 7,828,661-row reference. [Machine results](evidence/ingestion.json) · [design](etl-design.md) · [spatial evidence](spatial-data-validation.md) · [commands](../etl/README.md).

## Preflight and storage budget

Branch `feature/m4-backend-api`, HEAD/local main/origin main `40d0ec34ef686fe234c3601180faf319b1c165c2` (also checked `ls-remote`). Local `feature/m1-schema` at `8a83803`; origin M2 `73188fe`, M3 `74bec91`. No files staged. [Exact initial modified/untracked inventory](evidence/initial-git-status.txt); took local SHA-256 inventory before edits. No stash/reset/checkout. M4 work and its tests remain on the same working tree; only a dated addendum to the original integration review. No frontend feature or migration changes.

Verified local Docker engine/project `nyc311-platform`, `db` service, checkout, dedicated `nyc311-platform_pgdata` and single `127.0.0.1:15439 → 5432` publication. The guarded DB connection checks server system identifier, DB and role (`nyc311`, `nyc311_local`). Existing Alpine override. PostgreSQL 16.16 / PostGIS 3.7.0. Revision `0001_nyc311_snapshot` at head and Alembic check clean. Initially **0 facts**, no raw/stg/etl/bench schemas, no source files/manifests in data or `.local`, no scratch DBs, database 16,604,183 bytes. No generic/Windows PostgreSQL or other container touched.

Preflight: WSL 15 GiB RAM (~13 GiB available), 8 GiB swap, 8 CPUs. Docker engine 8 CPUs / 16,771,039,232 bytes, no additional limits on this container. WSL filesystem ~926 GiB available, project pgdata filesystem ~951 GiB available (virtual capacity, **not** a promise of physical disk); Windows C: ~281 GiB, D: ~66, E: ~366, F: ~62 GiB free. No resource limits raised. Single fetch/DB writer and one comparison session. Working budget for the small run: ≤64 MiB private CSV (4 MiB/page), allow up to 256 MiB raw ledger/JSON/staging, 128 MiB normalized data/indexes, 512 MiB workfiles/layouts and at least 1 GiB free headroom for WAL/checkpoints/ordinary growth. These are planning allowances, not measured peak WAL/RSS. Compare uses a 512 MiB temp-file ceiling. Actual private capture ~1.7 MiB; no redundant bulk exports.

## Repairs and evidence

| Previously reproduced failure | Implemented repair | Regression or executed verification |
|---|---|---|
| Whole-month/offset fetch; partial/header-only files accepted | Counted explicit half-open interval, allowlisted versioned CSV, stable keyset, bounded bytes/rows/pages/time/retries, atomic data then manifest | `test_verified_recovery`: header-only mid-capture fails without advancing; verified prefix resumes, cap/truncation and tie-break asserted. `test_legacy_and_projection`: unknown header/legacy input refused. |
| Filename/size replay, mtime, multiline miscount | Manifest and SHA-256 verification, exact CSV records/field count, immutable capture/page/raw line identity, UTC fetch clock | Same-length mutation refused; quoted multiline counted once; touching part doesn't change stored observation; no duplicate raw rows on repeat. |
| Partial raw load/checkpoint | Raw rows + part record in one page transaction; sanitized failure event | `test_raw_failure_and_restart`: injected second-line failure leaves zero landed rows/parts; retry accepted both. |
| Wrong winner, equal-time rewrites, stale/clock regressions | Validate group before write, exact null-safe mapped payload and original fetch/portal clocks, hold ambiguous groups, table write lock, strict `>` on upsert | `test_precedence_and_reconciliation`: identical within-page duplicate, conflict within page and against fact, same-time replay keeps `ingested_at`, older ignored, three contradictory portal cases held; newer complete correction with earlier creation keeps PK, clears legitimate close and resists delayed old extract. Portal-update window includes an older-created request. |
| Malformed input cleared accepted fields | Strict floating dates/explicit portal offsets; separate absent vs invalid; keep exact keys/categories, preserve null vs literal unknown | `test_invalid_observation`, `test_labels_and_wall_times`, `test_precedence_and_reconciliation` verify bad close/longitude/mismatched location leave accepted date/point intact. |
| CRS assumed; mismatch ignored | Use documented Socrata WGS84 Point only with confirmed, checked and agreeing pair; separate world/bbox checks | Finite pair, origin, mismatch, offset and absent tests; 4,972 matching real points. No public radius change. |
| Autocommit dimensions, facts and latest-run finalizer | Single transaction for typed staging, dimensions, fact upsert and per-row dispositions/accepted flag; no update to max(run_id) | `test_failure_and_retry` independently fails dimension, fact, and checkpoint via scratch CHECK constraints. Each rolls back all dims/facts/decisions; failure recorded, DQ process returns 1, retry succeeds. |
| DQ false success and comparing unlike grains | Manifest → actual raw → mapped/terminal disposition → accepted key and observation checks, independent population/FK/left-join counts; nonzero error exit | Actual subprocess test on failed checkpoint (and missing configuration); forged duplicate disposition fails; all checks passed on real data/replay. |
| Full raw source and coordinate exports | Select only retained fields at source, private parts and DB; retire persistent benchmark export. No arbitrary CLI mapping-version override | Exact header tests; no address/narrative field in projection. Tests and result artifacts contain no real request rows/precise locations. |

## Real run and coverage

Requested New Year's Eve to New Year's morning, `[2024-12-31T18:00:00, 2025-01-01T06:00:00)` floating creation time. Count query returned 6,356. Acquired the first **5,000**, ten 500-record pages, **1,646,458 bytes**, in **55.442 s wall time**; observed max creation **2025-01-01 02:28:51**, min **2024-12-31 18:00:00**. It is a **truncated prefix**; do not mark 06:00 processed, or describe December/January as complete months. No frozen source transaction. Manifest hash `dcfa45912da355b0420a7eaaaa6affa51b0bad7e1a6ba55c883e045b60848840`. The app exposes observed bounds; this handoff/manifest gives the additional truncation context.

1. First ran new offline and disposable DB regressions. Rehearsed the actual capture in a newly migrated UUID scratch database; import ~1.18 s, DQ passed, verified replay; dropped only that database.
2. Verified target was still empty. Application landing + acceptance **1.092 s**, ten committed pages. 5,000 raw → 5,000 staged decisions → 5,000 inserts; **0** rejects/holds/conflicts/duplicates/stale/updates. On repeat, all ten checkpoints already accepted; the full ordered fact digest **including ingestion timestamps and IDs** and the DQ result stayed unchanged. No part failure events in the application DB. This is checkpoint idempotence; separate synthetic tests exercise the equal-time fact rule independent of checkpoints.
3. Fact/left-joined/distinct scoped key counts all 5,000; no invalid required keys or orphan agency/category/source. Latest original observation `2026-11-24T04:42:01.993286Z` (local run clock; not a business date). 12 agency codes, 91 exact categories, zero missing agency/category/creation/borough. Reported labels: Bronx 2,324; Brooklyn 975; Queens 940; Manhattan 628; Staten Island 132; `Unspecified` 1. Boroughs are **reported** not point-in-polygon. Verified coordinates 4,972 (99.44%); 28 absent (0.56%); outside rough NYC QA box 0. 4 Closed/missing close (0.08% of all), 1 non-Closed with date (0.02%), no negative intervals. Retained as source findings, not loader errors. Rates and denominators in JSON. **No error-level DQ failures.**
4. Post-ingest DB size **23,763,991 bytes** (includes shared infrastructure); ETL-owned table+index relations **4,628,480 bytes**. Four normalized public relations **2,506,752 bytes** = 1,384,448 table incl. TOAST + 1,122,304 index; 24,576 sequence bytes separately. Fact alone 1,335,296 table + 1,040,384 index. Later introspection/experiments can grow catalogs, so DB size isn't a normalized-storage benchmark. No temporary candidate index persists in public.

## Remaining limits

`AGENTS.md` says **do not store bulk data**. No 100k/1M/3M or 7.8M stage was started, even though the small run passed. Relaxing that rule needs a separately approved storage/retention location and capacity plan. Do not chain small captures to evade it. Before any scale-up, redesign the bounded whole-population fingerprint/oracle for streaming, examine write locks and WAL/disk headroom, test ingestion throughput and choose complete/windowed cohorts. Current CLIs cap captures and acceptance for this small project run. The legacy reference cannot be certified. No historical backlog, guarantee of full geographic representativeness, crash-proof external source, or lossless CDC. Local environment and original private files are required for byte-identical replay. DQ is not a cryptographic attestation of publisher authenticity. Raw access/retention and public point disclosure remain local policy decisions, not a production RBAC deployment.
