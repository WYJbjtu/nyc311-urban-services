# Member 3 — real-data performance evaluation

## Accepted 2025 scale experiments (v1)

**100k and 1M completed; 3M attempted and stopped by the memory gate.** [100k results](evidence/scale-100000-v1.json) · [1M results](evidence/scale-1000000-v1.json) · [3M stop](evidence/scale-3000000-stop-v1.json) · [reproduction](scale-execution.md). The two measured tiers have the same frozen base of 3,018,653 accepted 2025 facts; 3,406 December facts were excluded. The capture-chain SHA-256 is `a51c4b1447e8912d33b498233cccb28e49a199cc96d7c80d6569befcb7766847`. Sampling was by `cityquery-hash-v1` and exact key tiebreak, not by time or independent draws. Each tier records its own digest. The 3M tier had enough eligible records; it did **not** produce a completed comparison.

At each completed tier: all six contracts, nine parameter cases, same retained columns, constraints and comparable baseline/candidate indexes. Independent SQL parity and normalized/flat equality precede measurements, including ordered continuation where applicable. Five read trials per case/layout/configuration, alternating layout order; one fresh matched indexed insert and 1,000-key upsert per write configuration at scale. Client SELECT and server EXPLAIN are separate executions. Results are single-session warmed PostgreSQL 16/PostGIS temporary relations, not production latency or five independent write trials.

| Tier | Baseline normalized table / indexes (bytes) | Baseline flat table / indexes (bytes) | Baseline B/request N / F | Candidate extra bytes per layout | Candidate build ms N / F |
|---|---:|---:|---:|---:|---:|
| 100k | 26,476,544 / 17,891,328 | 34,947,072 / 20,545,536 | 443.68 / 554.93 | 4,079,616 | 94 / 86 |
| 1M | 263,397,376 / 168,607,744 | 349,151,232 / 195,870,720 | 432.01 / 545.02 | 40,583,168 | 1,276 / 1,053 |

Dictionary/source relations including their indexes account for **163,840 bytes** in each normalized layout, already included. At 1M normalization saved **113,016,832 bytes** versus flat baseline. Largest sampled explicit temp footprint including cohort: 134.14 MiB at 100k, 1,294.75 MiB at 1M. Sequences and per-relation storage are reported separately in JSON.

**1M median server execution ms** (each cell normalized / flat; matched counts are before the 100-row search limit):

| Contract / case | Matched | Baseline N / F | Candidate N / F |
|---|---:|---:|---:|
| q1 unfiltered | 1,000,000 | .217 / .070 | .173 / .059 |
| q1 selective DCWP | 5,224 | 2.950 / 3.807 | .096 / .046 |
| q1 DCWP narrower time | 2,329 | 1.704 / 1.869 | .179 / .087 |
| q1 broad NYPD | 475,288 | .195 / .067 | .216 / .066 |
| q2 agency/category | 1,000,000 | 328.864 / 309.423 | 324.200 / 241.626 |
| q3 closure | 1,000,000 | 1,177.097 / 1,199.044 | 1,382.755 / 1,358.370 |
| q4 reported borough | 1,000,000 | 228.013 / 271.544 | 226.170 / 176.502 |
| q5 local radius | 13,902 | 53.371 / 56.483 | 88.048 / 84.433 |
| q6 monthly | 1,000,000 | 335.438 / 347.065 | 353.919 / 361.370 |

**Why the candidate helps selectively:** At 1M the normalized DCWP query used the time-page index plus nested dimension lookups in baseline (25,895 local hits). With the agency index it needed **99** local hits, still delivered the same 100, and client median fell **4.262 → .599 ms**. The broad query used the time-page index in both, 164 hits. At 100k DCWP server median fell **4.352 → .217 ms** but client median **5.847 → 6.725 ms**: faster server work did not reliably imply lower observed client latency. At 1M q3 still hash-joined and sorted the entire cohort; 184 groups, 12,938/12,960 root temp blocks read/written baseline. q5's partial GiST bitmap scan produced 22,833 candidates, 13,902 exact matches versus estimate 99; ordering and limit returned 100. Do not attribute timing differences in these cases to an agency lookup they never used. Both JSONs include client/server min, median, max, plan estimates, loops and buffers.

**Write trade-off:** At 1M a fresh normalized indexed insert took **49.46 → 50.19 s** (baseline → candidate); flat **11.76 → 14.83 s**. Matched 1k upsert probe N **153 → 116 ms**, F **609 → 374 ms**. At 100k the corresponding initial loads were N **3.80 → 4.21 s**, F **.74 → .87 s**. The upsert probe includes finding the batch; a single trial with cache/order effects is not a general write-speedup claim. Retain the normalized application and existing time/GiST indexes. The agency index is a defensible *optional* choice for a measured workload dominated by selective searches, not a default for broad scans or closure analytics. No candidate index was installed in public.

**3M stop:** Both temporary layouts were constructed. In the baseline measurement phase the swap-free check fell below the start-of-tier value. No completed 3M timing or storage artifact survived; none is inferred from smaller tiers. Swap used was 524 KiB **after rollback**; that is not a measured peak or proof that this workload alone caused swapping. Subsequent samples were stable, >14 GB RAM available, and there were no surviving benchmark tables, public candidates or scratch databases. Do not lower the guard, clear swap, or retry against another DB. A future reviewed trial could batch the matched FK/index loads and persist completed phase evidence before the next gate.

## Historical New Year pilot (unchanged measurements)

**Scale follow-up:** [preflight, revised parity checks and not-run tiers](scale-handoff.md). The 1k/5k measurements below belong only to the original pilot; no results for 100k/1M/3M yet.

**Result:** executed four matched configurations × two nested real cohorts, all six read contracts (nine parameter cases per cohort), with five read trials and five bounded write trials per layout/config. [Full result tables](../benchmarks/report.md) and [aggregate evidence](evidence/performance.json). Only 1,000 and 5,000 are measured. No fabricated larger tier or synthetic spatial result.

## Input and experimental controls

- `benchmarks.freeze` verifies current capture DQ, accepted population digest and replay evidence. A new repeatable-read transaction rechecks the population fingerprint before taking a deterministic prefix by **external ID**, retaining request IDs, types, source provenance and precision. This is nested, not a random or representative sample of all NYC years. Capture, mapping, SHA-256 manifest, exact interval/truncation, accepted population and per-tier digests, code hash, Git HEAD, planner settings, versions and installed indexes are recorded in the JSON. HEAD alone does not identify the uncommitted implementation.
- Holiday changeover, requested `[2024-12-31 18:00, 2025-01-01 06:00)`, capped at 5,000, **incomplete**. 12 agencies / 55 categories / 997 points at 1k; 12 / 91 / 4,972 at 5k. No null code/category/borough in either cohort; literal `Unspecified` is not null. Full borough counts in [ingestion.json](evidence/ingestion.json). The two monthly buckets in the full cohort contain 3,406 and 1,594 requests respectively, **not monthly totals**.
- PostgreSQL 16.16/PostGIS 3.7.0, local Docker/WSL, 8 CPUs, engine memory 16,771,039,232 bytes; no additional DB-container CPU/memory cap. PG `shared_buffers=16384` 8-KiB pages, `work_mem=4096` KiB, `random_page_cost=4`, `max_parallel_workers_per_gather=2`, JIT on. Safety ceilings on statement duration/temp-file use; no forced scan/index or cache flushing. No concurrent ingestion. One client/session.
- Flat vs normalized: temporary tables copied from the same cohort, equal fact PK and source-scoped uniqueness, corresponding time and partial geography indexes, normalized foreign keys explicitly reinstated. Flat repeats source key/URL, exact category label and curated display name; its source projection, not additional dictionary FKs, assures consistency. Missing fields stay null. Same source/business clocks and spatial typmod. Four normalized relations versus **one** comparably projected flat relation. Heap main fork and TOAST breakdown, index and total bytes for **each relation** in JSON; TOAST is already in table bytes. Owned sequences separately, never added twice.
- Existing q1 selective/narrow and unfiltered controls retained. Added a **labelled** broad q1 case (NYPD) using the same SQL, not a change to API semantics. Fixed DOT matches 2.1%/2.38% of tiers; NYPD 84.4%/83.48%. Search returns at most 100. q2/q3/q4/q6 cover the full respective creation cohorts. q5 uses the existing local reference centre and 1,000 metres, non-null `geography`, same partial GiST configuration on both layouts. No public API/points/precise parameters published.

## Correctness before timing

`benchmarks/parity.py` reads the frozen cohort with **independent SQL**: correlated dimension lookups instead of the application joins; for q5 compute spheroidal distance on all candidate points without `ST_DWithin`. Independently filter `[start,end)`, sort/page, count null-aware groups, compute sample medians and exclusions using source times and group by source-calendar month. Compare ordered outputs against the contract and against the flat rewrite before timing each case. Also compare the next page after a full q1/q5 page against the independent paired anchor. Float comparisons against oracle tolerate `abs=1e-8`, `rel=1e-12`; layout outputs themselves must agree. Integration fixtures additionally exercise exact ties, missing groups and noneligible closure cases that may be rare in this sample. Real closure denominator: 4,992 currently Closed, 4 missing a close, **4,988 eligible**, 8 other/missing status. Never impute open duration zero.

Warm-up via ordered result verification, `ANALYZE` both layouts, then alternating layout order each repetition. Each run times a normal select consuming its rows on the client, then separately collects machine-readable `EXPLAIN (ANALYZE, BUFFERS, FORMAT JSON)`: **different executions**, not additive timers. Median/min/max reported for both. Only allowlisted nodes from the median server run survive: estimated/actual rows, loops, scan/index, buffer hits/reads, sort and temp usage; no predicates, source rows or query location. Temp relations use local buffers; apply no production parallelism/cold-cache inference. Candidate read phase follows baseline (warm/cache/order bias); sub-ms variation is material.

## Representative evidence (5,000; normalized)

- **Selective DOT q1:** baseline seq scan, estimate 119 / actual 119, join + quicksort, 100 delivered; 160 top-level local hits / 0 reads. Candidate bitmap agency index scan, estimate 119 / actual 119, sort still required; 55 hits / 0 reads. Server median **.326 [.318,.369] → .148 [.139,.179] ms**. Client median **.935 [.787,1.027] → .960 [.831,1.584] ms**. An index that reduces server work did not establish a client latency win here.
- **Broad NYPD q1:** existing page index can stop early; estimated 4,174 matches, returns 100. Candidate also used an index, but server **.099 → .107 ms**. Do not equate index selection with speedup.
- **q3:** 91 estimated and actual groups; scans 5,000 rows, hash-joins categories, sorts for aggregate/output, in-memory quicksort. Baseline **4.774 [4.601,4.864] ms**, client **4.840 [4.796,5.191] ms**; 159 local hits, no root temp reads/writes. Candidate does not index the median calculation.
- **q5:** 27 / 5,000 (0.54%) in radius; 8 / 1,000 in smaller tier. Baseline GiST bitmap prefilter estimated 38/actual 41 candidates at 5k, exact membership 27 vs estimate 1. Sort exact metres + ID; 39 local hits, no root reads/spill. N/F baseline **.079/.083 ms**; candidate **.081/.087**. This is a warm local analytical example, not a public proximity service or evidence of million-point latency.
- **Writes:** after all read/storage measurements, rebuild equivalent temporary layouts for each write trial; alternate variant/layout order, analyze, replay identical first 1,000 keys updating ingestion time, roll back. No accumulation of prior trial dead pages in the next layout. At 5k normalized client median **25.69 [24.16,28.47] → 30.19 [28.17,50.59] ms**; flat **21.78 [21.29,24.20] → 27.09 [24.97,44.84] ms**. A database write probe, not a whole-pipeline load, concurrency test or identical-replay ETL semantics.

**Physical decision:** retain the migration's time-page and partial GiST indexes, do not install the agency index. The 5k selective benefit costs 216 KiB/layout, slower measured writes and no consistent benefit across controls. Normalization pays dictionary overhead at 1k but saves table+index bytes at 5k. Neither conclusion establishes the break-even point beyond these cohorts. Bulk storage is blocked by the working agreement, not by a measured failed million-row experiment.
