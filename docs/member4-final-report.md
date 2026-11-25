# Member 4 final report — CityQuery

CityQuery now starts at a working NYC map, not a placeholder or an analytics form. From a borough or community district a reader can compare the matching reports, open the same cohort of requests, and inspect how the database behaves on measured workloads. The default is **October 2025 (336,697 requests)**, the latest verified complete month in the local edition.

## Delivered

| Workflow | What runs |
|---|---|
| **Explore** | Five real DCP borough outlines, 59 regular districts, street-level OSM context and permanent attribution. Volume, current closed percentage and eligible median layers; regional totals, parent shares, problem/agency rankings, monthly counts, district previews and an exact search link. Native region selectors and keyboard-selectable paths complement pointer controls. |
| **Quick Analysis** | Shared applied filters and six views: Problems, Agencies, Areas, Closure time, Trends, Cross-tabulation. Ranked facets, searchable exact categories, sortable report tables, charts, aggregate CSV, denominators and recorded-time exclusions. Trend change requires comparable full months; cross-tabulation retains all-group totals across column pages. |
| **Detailed Search** | Date, place/district, category, status, agency and channel; newest-first signed keyset pagination; allowlisted detail dialog. Missing text differs from withheld text. No addresses, raw narratives, ZIPs, request points or public proximity query. |
| **Database Lab** | Architecture and relational keys, ingestion/disposition context, six real parameterized contracts, normalized vs flat storage, index/plan/build/write/read evidence and limits. Measured 1k/5k pilot and 100k/1M campaign tiers remain distinct. The 3M resource stop is visible, not converted into a timing claim. |

Coverage uses a content-pinned receipt plus checks of the **installed** database (population, timestamps, monthly counts, accepted load parts). Verified: 3,018,653 accepted observations in complete Jan–Oct, 3,406 outside the window in partial December, 3,022,059 facts total. This describes captured/accepted observations, not a live mirror or a transactional upstream snapshot. Geography uses the exact *reported* borough and board, not analysis of incident coordinates.

## Performance conclusion

The original Bronx community-board 503 remains part of the record. Generic plans severely underestimated a broad Bronx selection: 2,581 estimated vs 665,832 actual on the creation-time index. A scoped predicate and transaction-local custom planning preserve result order without forcing an index or increasing the timeout. In the final original-interface run **17/17** cases passed; Bronx boards returned 17 groups, **124.46 ms median ASGI client time**. This is strong evidence of parameter sensitivity, not proof of what happened inside the original canceled execution.

The extended survey completed **49 HTTP cases without a cancellation**. October region statistics: 372.4 ms median loopback HTTP vs 379.15 ms PostgreSQL instrumented median, measured separately. The most expensive broad map read remained material: all ten months citywide, 3.92 s HTTP median. A separate instrumented series of that query canceled after one measured trial. **Do not promise every wide percentile query finishes under five seconds.** Keep exact results, narrow scopes and an explicit timeout state. No new permanent indexes, schema changes, fabricated timings or 3M dual-layout work.

## Validation and artifacts

- **96 DB-enabled backend tests passed** (offline: 81 passed, 15 DB opt-outs); **16 frontend tests passed**. Locked installs, Ruff lint/format, strict TypeScript/production build, Alembic revision/drift checks and diff whitespace checks passed.
- Independent SQL compared real partitions, medians, exclusions, grouped view counts, district pairing and keyed page results. Chromium exercised all four pages, real local geography/remote tiles, keyboard navigation, filtering, report switches, CSV, drilldown, pagination/modal, failure/retry and multiple viewport sizes. This was not a concurrency or cross-browser certification.
- [User guide](frontend-user-guide.md) · [Map sources and disclosure](map-data-sources.md) · [API contract](api-contract.md) · [Frontend architecture](frontend-architecture.md) · [Design system](design-system.md).
- [Query measurements, diagram of the failure mechanism in numbers and commands](application-query-performance.md) · [Validation matrix, reproduction and limitations](final-integration-validation.md) · [aggregate HTTP evidence](evidence/member4-application-v1.json) · [redacted server plans](evidence/member4-query-plans-v1.json). Private logs/screenshots remain Gitignored.

## Working tree handoff

Branch `feature/m4-backend-api`, HEAD `f28b476`. **No reset, staging, commit, push or merge.** At the start, `.gitignore`, the Member 2 acquisition/reconciliation work under `etl/`, Member 3 scale machinery under `benchmarks/`, campaign/benchmark tests, scale handoffs and evidence were already changed/untracked. Those are prior work, not new Member 4 deliverables. `.local/m4/initial-status` and the 14 original evidence SHA checks were retained for comparison.

This pass adds/updates `backend/app/{api,db,schemas,services}`, the React pages/shared components/client and styles, `frontend/public/geography/nyc-districts.geojson` and its narrow ignore exception, dependency locks/licenses, app-specific tests, `frontend/scripts/inspect.mjs`, four diagnostic/validation scripts under `scripts/`, the docs above and two new aggregate evidence JSONs. The existing migration, `.env`, override, volume, frozen benchmark sources, ETL records and campaign budget were not replaced. Final fact digest `9767c5876521e37918c8ccc4ec73224f`; no retained candidate index or scratch DB. The remaining **72,858** budget is unused allowance, not permission or a reason to fetch more.
