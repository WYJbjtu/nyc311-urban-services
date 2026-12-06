# Neighborhood matching · local review edition

**Installed and measured**, not a proposal. PostgreSQL 16.16 / PostGIS 3.7.0, `nyc311-platform/db`, `nyc311`. The four core relations, reported labels, existing indexes and frozen Alembic revision remain in place. No new 311 records. Statistical neighborhoods are approximations; a 2025 polygon is not evidence of an individual's address or a definitive neighborhood name.

## Inputs and method

See the [source register](map-data-sources.md#analytical-boundaries-for-local-neighborhood-review) for URLs, edition, timestamps, checksums, use limitations and CRS. We used DCP’s November 2025 **25D** shoreline-clipped shapefiles, not the later 26C Open Data geometry, the schematic asset, or viewport extents. All 262 NTAs, 2,325 land/part-land tracts and 71 CDs/special areas passed `ST_IsValid` and nonempty checks. The 2021 equivalency file has 2,327 distinct tract GEOIDs: all 2,325 mapped tracts agree on NTA and CDTA; the two additional crosswalk entries do not create polygons. A CDTA is not a CD.

The input position is the accepted `geography(Point,4326)` only. Cast to geometry, then **transform** from WGS84 to the polygons' native NAD83 NY Long Island US survey feet (EPSG:2263). Assigning the verified native SRID on shapefile import is not reprojection. For each layer independently, find all official codes whose full polygon **covers** the point. Covers includes the boundary; two different codes on a shared edge → ambiguous, **no** winner. No snap, nearest, buffer or tolerance. For speed only, `ST_Subdivide(geom,128)` builds lossless pieces with a temporary GiST index; distinct `(kind,code)` before counting prevents seam duplicates. Identical transformed points share the lookup within a batch, not the fact identity. Missing points, outside points and ambiguous results remain one assignment per request. Rendering alone generalizes geometry (15 native feet plus a six-decimal geographic grid).

## Full-population reconciliation

| Disposition | NTAs | Census tracts |
|---|---:|---:|
| Uniquely matched | 2,977,346 | 2,977,346 |
| Multiple official codes | 0 | 0 |
| Valid point, no covering polygon | 610 | 610 |
| No source-validated point | 44,103 | 44,103 |
| **All accepted facts** | **3,022,059** | **3,022,059** |
| Distinct areas with matches / official polygons | 259 / 262 | 2,322 / 2,325 |

2,977,956 valid points; coverage **99.980% of points**, **98.520% of facts**. The 259 matched NTAs include all **197 regular neighborhood NTAs**; the other 62 matched statistical areas are special types, never shown as neighborhood counts. The two layers are alternatives, not independent additive populations. No disagreement between the unique NTA and the unique tract's crosswalk parent in this edition. The full CD layer also had 610 valid points outside, no multiple matches. Out-of-polygon does not imply bad coordinates: shoreline clipping, release/measurement differences and source errors are possible; cause not inferred.

- Unique tract's geographic borough vs one of five exact reported borough names: **3,523 disagreements / 2,977,191 comparable**. Use tract county/borough, not NTA name/prefix or CDTA.
- Geographic CD (including special areas) vs an exact regular reported board **and borough**: **9,097 disagreements / 2,949,091 comparable**. Other/missing reports are not disagreements. No replacement of the reported attributes.
- **161** NTAs contain uniquely matched requests from more than one regular *reported* district. This need not mean a geometric boundary crossing. Every marker counts `reported borough + board × exact selected creation interval × unique NTA`, not the whole NTA and not a spatially redefined district. No cutting a polygon or assigning proportional counts. An NTA's anchor can be outside the selected district.

## Ownership, version and refresh

`scripts/build_neighborhoods.py` is an offline edition builder, **not** API startup or a core-table migration. `cq_spatial` is project-owned by `nyc311_local` on the verified pgdata volume. It contains the full-resolution area register (`kind,code` PK); assignment (`request_id` PK, counts of candidate codes, nullable unique codes, has-point, month, reported district); and one edition receipt. No fact coordinates duplicated into the persistent assignment. A derived `(district,month,nta)` B-tree supports filtered counts and selected-area reads. No new permanent fact indexes. Map and detail reads join assignments to facts by request PK. The stored month narrows index candidates only; every count, rank, percentage and median uses the exact half-open `created_at` predicate. The median is computed directly over eligible observations, never from monthly medians. No interactive point matching.

The version triple is **ordered accepted digest `9767c5876521e37918c8ccc4ec73224f`, `DCP-25D`, `covers-2263-distinct-v1`**. Builder checks the pinned ingestion receipt, population metadata, accepted parts, complete months, monthly counts and streamed ordered digest before publishing. All build writes commit together, including the initial trigger setup. SHARE locks on facts and categories exclude concurrent corrections; schedule offline, not during ingestion. Queries can still read. Statement-level triggers on facts, categories, areas and assignments set the edition not ready in the **same transaction** on insert/update/delete/truncate. Each read checks readiness, all four enabled triggers, and version triple in its checked repeatable-read snapshot. Verified month ranges describe completeness, not eligibility: the service measures their overlap with the exact interval. An interval with some covered days is partial; outside the complete months an indexed existence check can establish observed (partial) data, never completeness. The Dec 31 evening pilot therefore counts as partial. No coverage or observations → unavailable. Missing tables, incompatible version or invalidation → unavailable; never fall back to invented values. Like other atlas reads, a browser display represents the last successful read, not a live subscription. Admin disabling triggers, replication-role bypass, tampering with the edition row or restoring an inconsistent backup is outside this trusted local-host model.

From the repo root, after normal Compose ownership checks (see [deployment](deployment.md)), with the campaign and benchmarks idle:

```sh
uv sync --locked
# First installation only; existing schema intentionally causes refusal.
uv run --locked --env-file .env python -m scripts.build_neighborhoods
# Explicit rebuild of this same reviewed, checksum-pinned edition only:
uv run --locked --env-file .env python -m scripts.build_neighborhoods --refresh
```

**Already installed here; do not rerun to view it.** Refresh replaces only derived rows transactionally. On failure, rollback; do not clear a stale flag manually or bypass a failed capacity/correctness check. A genuinely changed accepted edition requires a new reviewed receipt/digest; changed boundaries/method need new pins, policy review, new version triple and explicit upgrade of the derived schema/edition. The old version cannot be refreshed as if it were the new one. No automatic upgrades, volume removal or rollback of the core schema. To stop serving this module simply stop its local review process.

Batches of 25,000 PK slots join inside PostgreSQL. The builder uses the existing WSL/physical backing/volume capacity checks (43 GiB free; ≥4 GiB available RAM), reads remaining swap before every batch, performs periodic full screens, checks WAL growth against 6 GiB, and caps statement/lock/workfile budgets at 180 s / 5 s / 1 GiB. The review API **does not use the writer timeout**. No scale layout rebuild or reset of its stop latch. Boundary-only source bytes, build/parity receipts and screenshots live under ignored `.local/neighborhood/`. See [performance](application-query-performance.md#neighborhood-review-edition) for observed costs.

## Correctness checks

- `scripts/check_neighborhoods.py` — original installation verification (historical, not repeated for date support): direct `ST_Covers` against independently indexed **unsplit** polygons; 3,109 sampled facts × three layers = **9,327 comparisons, zero disagreements** (candidate counts and final unique code). Separate full direct joins for October Brooklyn 302 (6,587), October Bronx 201 (3,889), January Queens 407 (5,733). Every released marker/detail count and leading category, rounded closed percentage and independently ranked median matched. All observed withheld area URLs rejected. The three cohorts showed 6, 1 and 6 publishable NTAs respectively; one publishable area is not a district total.
- Current read-only verification: `uv run --locked --env-file .env python -m scripts.check_neighborhood_dates`. SQL starts with source-reported borough and board on **facts**, uses inclusive `created_at::date BETWEEN`, joins only the persisted NTA by ID, independently ranks categories and computes the median from the middle one/two sorted observations. It verifies the exact released set, marker/card counts, both secondary suppression tests, complementary suppression, coverage fields and direct detail denials. **40 cohorts / 120 released cards**, districts 302, 201, 112 and 407; the required one-day, 7-day, partial-month, cross-month, multi-month and full intervals, pilot day, pilot plus ten January days, entire observed edition including pilot, and no-coverage window. No new PIP or build. Private aggregate receipt: `.local/neighborhood/date-parity.json`.
- `tests/test_neighborhood.py`: synthetic PostGIS shared edges, duplicate same-code pieces, two reported districts sharing a unique NTA, missing/outside points, invalid polygon constraint, exact midnight inclusion/exclusion, empty/partial/unavailable distinction, stale-after-coordinate-update, release complements, special-area exclusion, invalid date/unsupported filter rejection, remote/record access denials, real query cancellation and five-second timeout with pool reuse. Synthetic writes are only in guarded scratch DBs. Full-build fact PK/count reconciliation and validity checks are independent of those synthetic tests.
- Policy and UI: [disclosure](spatial-disclosure-policy.md), [interaction, screenshots, validation and exact file inventory](member4-atlas-refinement.md#neighborhood-review-delivery).
