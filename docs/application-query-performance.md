# Application query performance — accepted NYC edition

**Decision:** keep the normalized schema and installed indexes. Use selective application SQL and transaction-local custom planning. Keep the five-second PostgreSQL statement timeout. The Bronx board read passed the final parity/timing run; a different, substantially heavier all-city duration aggregation remains near the limit.

Source: [aggregate API and board evidence](evidence/member4-application-v1.json), [sanitized atlas plans](evidence/member4-query-plans-v1.json), [original scale API](evidence/scale-api-v1.json), [original fresh-pool diagnostic](evidence/scale-boards-v1.json). These are distinct runs on the same ordered fact digest, not replacements for failed observations. The full DB holds 3,022,059 facts; the ten-month creation window selects 3,018,653. The temporary-layout [benchmark](member3-performance-evaluation.md) has a different population, cache and experiment design.

## Why investigate planning?

The earlier full-population ASGI run completed 16/17 cases. On the fifth Bronx boards attempt, after three timed successes, PostgreSQL canceled the statement; HTTP 503 at **5,008.57 ms** client elapsed. A fresh-pool diagnostic passed all 17 Bronx groups, 665,832 matches. During M4 investigation an original-query call took about 5,004 ms client time but returned 200: client elapsed and server cancellation are not interchangeable. The original failed session's plan was not retained. There is no proof of a single root cause.

`profile_app_boards.py` compared exact ordered rows before timing `EXPLAIN (ANALYZE, BUFFERS)` three times. The original q4 uses optional OR predicates and a category join even for broad, unfiltered categories. Application SQL emits only active predicates, compares the category key via one exact lookup if needed, groups reports at the selected level and preserves null groups and tie order. Inputs remain bound, never interpolated user SQL. **Ordinary warm plans were already fast**:

| Borough/window/category | Matches / groups | Original server median ms | Scoped server median ms |
|---|---:|---:|---:|
| Bronx, Jan–Oct, all | 665,832 / 17 | 128.332 | 127.015 |
| Queens, Jan–Oct, all | 739,122 / 20 | 128.012 | 127.973 |
| Bronx, October, all | 79,489 / 16 | 97.951 | 99.050 |
| Bronx, October, Noise - Residential | 25,986 / 13 | 107.766 | 106.218 |

`check_plan_sensitivity.py` used fixed PostgreSQL PREPARE/EXECUTE cases to isolate bind sensitivity. **Single instrumented executions**, not trial medians:

| Broad Bronx | Server ms | Fact access | Estimate / actual (per loop) | Loops | Shared reads / hits |
|---|---:|---|---:|---:|---:|
| Original, forced generic | 1,037.439 | `ix_requests_created_page` | 2,581 / 665,832 | 1 | 115,000 / 11,659 |
| Original, forced custom | 126.654 | parallel sequential | 274,090 / 221,944 | 3 | 83,793 / 13,453 |
| Scoped, forced generic | 684.709 | `ix_requests_created_page` | 2,518 / 665,832 | 1 | 117,722 / 8,937 |
| Scoped, forced custom | 171.700 | parallel sequential | 274,090 / 221,944 | 3 | 83,796 / 13,450 |

The scope rewrite alone does not fix generic estimates. Even with the category predicate, the generic scoped plan estimated 17 vs 149,693 matching facts on the creation index. Custom planning uses actual date/region binds and may still choose indexes for selective searches. `Reader.snapshot()` sets `plan_cache_mode=force_custom_plan` **locally** for the checked transaction. No global configuration, planner method disabling, data rewrite, cache flush, permanent index or timeout increase. Replanning adds per-statement planning work. Cached pages, concurrent work and timing instrumentation also matter.

## Final application observations

**Original interface:** one warmup, five timed ASGI calls per case, actual DB pool, excludes network and browser rendering. All **17/17** passed. Bronx boards: 120.80–125.01 ms, median **124.46**; Queens median **123.12**. Citywide q4 median 147.95 ms. Full-window closure median 2,887.87 ms. Independent SQL checked answers/ordering and continuation where applicable.

**Extended interface:** 49 serial loopback HTTP cases; one warmup then **three** measured calls, no failed calls in the recorded run. Includes decoding/status checks, scoped oracle comparisons and three **latency-only** full-city aggregate cases. Times below are milliseconds; full spreads and narrower-cohort cases are in JSON. Additional server measurements are **separate executions**, not HTTP time minus overhead.

| October 2025, citywide | Server median (3 instrumented plans) | HTTP median (3 calls) |
|---|---:|---:|
| Problems | 96.47 | 101.0 |
| Agencies | 107.50 | 110.3 |
| Areas | 98.22 | 100.1 |
| Cross-tabulation | 100.59 | 100.3 |
| Trends | 49.94 | 38.6 |
| Closure by category | 317.58 | 307.3 |
| Cohort summary | 508.91 | 379.8 |
| Map regional measures + total | 379.15 | 372.4 |
| Facet / composite profile | not separately profiled | 97.9 / 252.5 |

Ten-month Bronx grouped areas: 125.0 ms HTTP median; full Bronx map regions 665.9 ms. Combined Bronx district/problem/agency/status/channel request retrieval: first page **123.6**, continuation **126.3**, detail **2.3** ms HTTP medians. The first combined search's instrumented median was 119.50 ms. The selective combined case used a parallel scan/top-N rather than the creation index; that's an observation, not justification for indexing every facet. Edition verification median 506.0 ms; options 280.4 ms. No metadata polling loop.

**Remaining edge:** full Jan–Oct city regions (counts and exact closure percentiles for regions *and* total) completed three HTTP calls at **3,799.6 / 3,923.5 / 4,298.2 ms** min/median/max. A subsequent three-trial `EXPLAIN ANALYZE` series of that same SELECT **stopped with `query_timeout` after one completed measured trial**. No three-run median for that series. The October region plan used external merge sorts (2,294 temp reads / 2,303 writes at root); the full-window grouped closure plan read/wrote 32,100 / 32,544 temp blocks. The ordered-set aggregate is expensive; don't average district medians to replace it. Map drilldown obtains the parent share using simple counts or the existing borough partition, not an extra citywide median query. A future optimization could fetch only measures needed by a layer or introduce a reviewed edition-specific summary. Never report timed-out data as zeros. No load test, cold-cache guarantee, SLA or inference about unmeasured 3M layouts.

## Neighborhood review edition

Measured separately from the historical layout experiments above, on the complete installed edition. Version and denominators: [matching report](spatial-neighborhood-matching.md). Indexed full-geometry pieces were **temporary builder inputs**. No persistent fact index or per-interaction spatial fact join. Count reads group the derived district/month partition; only selecting an authorized NTA joins its request IDs to facts for ranking and an exact eligible median. Tract context joins *polygons only*, one district at a time.

- **57.73 s** matching 3,022,059 facts in 25,000-ID batches; **98.30 s** through final precommit checks including streamed fact digest, ingestion evidence, source verification, import, indexing, matching and reconciliation. Single successful build, not a throughput SLA. First development attempt rolled back on a SQL alias syntax error before matching; no partial edition published.
- Derived tables + TOAST + indexes: **334,487,552 bytes** (318.99 MiB); indexes **98,115,584 bytes** (93.57 MiB). Assignment PK 67,895,296 bytes, district/month/NTA index 30,056,448, edition + polygon PKs 163,840. Index maintenance included in build time, not separately timed. No permanent subdivision table, geometry on assignment, or experiment on core fact layout.
- Python driver peak RSS **80,848 KiB**; minimum sampled host available memory **15,261,364,224 bytes**; no sampled swap decline. Cluster WAL LSN advance at last guard **754,877,744 bytes** (not attributable solely to relation size). Guards are samples, not continuous PostgreSQL process peak measurements; no cold-cache or concurrent-load claim.

Actual built local review origin, three serial loopback HTTP calls per path, median milliseconds. Cards were checked **for every released NTA**, not just one convenient example. Includes validation/serialization. Raw aggregate-only receipt `.local/neighborhood/parity.json` stays private.

| Cohort | NTA catalog/counts/coverage | Selected-card median range | Tract outlines (no counts) |
|---|---:|---:|---:|
| Brooklyn 302, Oct | 12.10 | 5.41–14.23 | 55.73 |
| Bronx 201, Oct | 5.53 | 12.20 | 33.33 |
| Queens 407, Jan | 13.42 | 5.89–9.22 | 25.01 |

All three cohorts used real filters and independently checked membership. Separately exercised one tract-context service read for **each of the 59** regular districts (October); maximum 106 outlines, slowest 75.7 ms in that run. An exploratory **all-districts-at-once** polygon-intersection diagnostic timed out at five seconds; there is no such API. Neither that diagnostic nor the earlier benchmark stop was retried with a relaxed reader timeout. Synthetic slow-query timeout, disconnect cancellation and pool reuse are integration-tested. Browser requests use abort signals and stale-response rejection.

## Reproduce without acquisition or layout rebuilding

After the ownership checks in the [README](../README.md), run the local API on 8000. From the repo root, **one check at a time**:

```sh
uv run --locked --env-file .env python -m scripts.profile_app_boards
uv run --locked --env-file .env python -m scripts.check_plan_sensitivity
uv run --locked --env-file .env python -m scripts.validate_member4
uv run --locked --env-file .env python -m scripts.profile_atlas
uv run --locked --env-file .env python -m benchmarks.scale --api
```

Diagnostic outputs are local under `.local/m4/`; archive them privately first if retaining multiple runs. `profile_atlas` stops measuring a canceled case, records it and returns nonzero if any case failed. `--api` is the frozen-population **API-only** comparison with a versioned local receipt, not a layout trial. Do not run `--tier`, erase the 3M stop receipt or adjust resource baselines. Preserve historical evidence unchanged.
