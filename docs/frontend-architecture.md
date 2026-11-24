# CityQuery frontend foundation · Member 4B-1

**Delivered:** a shared shell and routes, live snapshot/readiness handling, local typography, CSS tokens, coverage-based filter controls, view selection and a limited exact citywide category facet. **Not delivered:** completed analytical reports/charts, interactive maps, search/detail workflows or measured benchmark displays. No change to the backend, ETL, schema or benchmark query contracts. [Design system](design-system.md) · [wire contract](api-contract.md) · [backend handoff](member4-backend-handoff.md) · [data approval gates](integration-review.md).

## Entry points

| Fragment route | Foundation now | Next slice |
|---|---|---|
| `#/explore` (default) | Regional-statistics sidebar for the NYC snapshot, exact count and creation range when available; noninteractive geographic index | Approved boundaries and regional counts before any local drill-down |
| `#/quick-analysis` | Fixed `Quick Analysis` heading, one set of filters, six view selectors, explicit empty/unavailable/not-connected states | Connect complete, correctly scoped reports one at a time |
| `#/detailed-search` | Service-request workspace and snapshot gate | q1 with five optional exact filters, bounded dates, keyset continuation and allowlisted detail |
| `#/database-lab` | Repository evidence register, independent of DB availability | Read-only architecture/SQL documentation, then approved measured plans/storage with cohort, version, date and methodology |

`App.tsx` owns the shell, route subscription and the two shared reads. Hash links allow refresh/deep links/back/forward without server rewrite rules. Unknown routes get a not-found view. A page change updates the document title and focus, not the dataset or its count. Quick Analysis owns its filters across analysis views, not across unrelated primary pages or a reload. Don't put secrets or signed request cursors in URLs or local storage.

## Data path and failure model

1. `api/client.ts`: same-origin GET, `URLSearchParams`, abort signal, no browser cache of mutable responses. Decode JSON as `unknown` at the boundary. Distinguish dependency 503 (including the special `/ready` body) from invalid payload/other HTTP/network errors. No generic database URL or cross-origin fallback. In development, `vite.config.ts` proxies both `/health` and `/api/v1` to the loopback API; a deployment needs an equivalent same-origin reverse proxy, not a client-side server secret.
2. `api/snapshot.ts`: `/health` is process-only. Separately require a successful `/api/v1/ready` before requesting `/api/v1/dataset`. Use the latter response for the actual count/range: these calls do not share a transaction. A successful 0 is empty, a positive count with null dates is loaded-but-undated, a failed read is neither. This foundation consumes only the fields it needs from metadata. Exact counts aren't polled. Retry/refresh is manual; a route or analysis view switch doesn't re-fetch the metadata.
3. `api/useQuery.ts`: stable reader identity (including filters via `useCallback`) + refresh generation own each read. Expose `loading | ready(data) | unavailable(message) | error`; abort on replacement/unmount and ignore late completions. Don't show results for the previous identity while the new one is in flight. `components/QueryResult.tsx` handles progress, unavailable/error with retry, and a separate reusable empty presentation after success. No example dataset, service worker cache or hidden demo mode.
4. Carry source timestamps as offset-free wall-time strings; never rezone them in the browser. Keep observation/ingestion instants separate. For forthcoming search, `request_id` **and** `external_request_id` remain strings; render reported nulls as missing, not as invented labels or numeric zero. Changing any filter/limit resets the cursor; invalid/expired cursor → restart page one. No frozen multi-page snapshot.

## Quick Analysis filters and precision

`pages/QuickAnalysis.tsx` owns borough, selected exact category and date selection above the six view buttons. The controls apply immediately; invalid draft dates produce **no applicable window**. All NYC omits `borough`; the five borough choices map to the exact uppercase reported labels (Bronx, Brooklyn, Manhattan, Queens, Staten Island). A citywide cohort also includes missing/other area values; it is not necessarily the sum of those five. All problems omits `category_label`. Do not treat these omission sentinels as source values. The boroughs are the product's geographic choices, **not** hardcoded report data or a default selected borough.

`analysis/dates.ts` builds “Latest 7/30 calendar days” backward from the last **observed creation day**, clipped to the first observed day. Show actual inclusive day bounds beside the preset. Custom dates are inclusive in the UI; send `[from midnight, day after through midnight)` with **no offset**, and validate increasing window ≤366 days and within observed calendar extent. Calendar arithmetic uses date-only parts, not the browser's timezone or today's date. An observed first/last day may be partial; min/max do not establish complete intervening days. If the snapshot is empty or wholly undated, do not select any production date. For q6, `partial_window` describes query clipping, not feed completeness; a month intersecting only partial observed coverage must not be labelled a complete observed month even if a query starts/ends at month boundaries.

### Category options: implemented subset and required extension

`/categories` is an alphabetical keyset **dictionary** with no request counts, time filter, borough, or search. It cannot satisfy a ranked facet. Never fetch q1 pages and count visible rows; never run one q4 query per dictionary label.

- **Implemented citywide bridge:** for a valid dated citywide window, request q2 **once** with only `start,end`. If `truncated === false`, the `(agency_code,category_label)` groups partition that cohort. Sum counts over codes by exact label; the pinned **All problems** count includes null category/agency rows. Null category is not a selectable fake label. Sort options by count descending, then English alphabetical order with an exact-string tie break. Search narrows displayed options, not counts. Keep the chosen option when search doesn't match or a later **complete** cohort gives it count 0. View/category changes do not reload the facet; date changes do. `analysis/problemFacet.ts` + `components/ProblemFilter.tsx` implement this without querying a missing endpoint.
- **Fail closed:** with a borough selected, q2 cannot constrain that borough: abort the previous facet and show “Borough category counts are unavailable.” If q2 is truncated, unavailable, or fails validation, do not use any partial sums. Preserve an existing selection with **count unavailable**, allow clearing to All problems, and never infer zero from omission in a partial/error response. Empty/undated snapshots do not issue analytics calls.
- **Proposed, NOT installed**: `GET /api/v1/facets/categories?start=…&end=…[&borough=…][&search=…][&selected_label=…][&cursor=…]&limit=…`. Reuse q1's exact source predicates and bounded wall-time creation window. Group facts by **category**, not agency/category; deliberately **exclude the applied category filter**. Return `cohort_count` before search (all problems, including nulls), `items[{category_label,request_count}]` for actual non-null source labels, `next_cursor` and an independent `selected` summary for the exact valid selected label even if off-page, unmatched by search, or zero. Search is a bound substring predicate for options only; agree on case/collation, stable count-desc/label-asc tiebreak, bounded limits and scope-bound cursor. `selected_label` is a lookup, **not** a cohort predicate. Re-fetch/reset continuation on borough/date change. Preserve a zero selection explicitly. Use one read-only snapshot per response for selected count, total and page, not a request per option. This proposal replaces the citywide bridge once M3/M4 agree and test it.

### Report coverage: what may be shown

All report endpoints below require `start,end`. All share the API's **500-group** limit and `truncated` flag. Never silently drop a filter, recompute totals/medians from a truncated list, or label a citywide result as borough-specific. “Supported” below describes the API, not a completed page.

| View | Existing contract / filter support | Required before full UI |
|---|---|---|
| Problems | q2 `agency-category` groups by **two** keys; no borough or category predicate. q3's `all_requests` is per category but ordered for median, not for ranked totals. | Ranked category totals for the window and optional borough/category, incl. missing bucket for the **report**. Only complete q2 citywide partitions are safely rollable; a page/top-N of pairs is not a category ranking. |
| Agencies | q2 pairs; no borough/category filters or direct agency totals. | Group by code server-side **after** applying window/borough/category; retain null codes. Do not infer a total by adding visible pairs. |
| Areas | q4 `boroughs` supports borough and category. Without borough, counts reported areas (including null/`Unspecified`); with one borough, grouping becomes its reported **community boards**. | Can connect now for supported cohorts. Change column labels/grain, never call boards neighborhoods. Indicate truncation; don't claim a full regional distribution on a partial set. |
| Closure time | q3 `closure-duration`: citywide creation window only, grouped by exact category. No borough/category predicates. | Add both predicates before aggregation. Preserve `eligible_requests`, all exclusions, `closed_over_365_days` flag and null median for no eligible cases. Never average group medians or assign open cases 0 hours. |
| Trends | q6 `monthly-volume`: category yes, borough **no**. | Add borough; show source-month counts, partial edges and missing buckets, not inferred zeros. Use actual coverage dates. |
| Cross-tabulation | q2 pairs give cells for All NYC/all problems only. Neither borough nor category bound. | Add both predicates. Return a bounded, clearly described matrix or paged cells with explicit totals/coverage; a missing pair among truncated cells is **unknown**, not zero. |

For M3/M4 review: share the predicate semantics and bound parameters, define response grain/order/unit and null/total rules first, then version/extend contracts and benchmark answer-parity tests together. Add mixed-borough/category fixtures, ties, empty/zero selections, truncated tails and half-open boundaries. Do not copy SQL into React, expose arbitrary SQL execution, or edit `benchmarks/query_contracts.py` to make a UI control appear functional. A supported table and its chart must use the same keyed response. Query usage is distinct from performance evidence.

## Explore progression and disclosure gates

| Level | Geographic evidence and sidebar | Drill-down gate |
|---|---|---|
| New York City | Begin with whole local snapshot count/time coverage; next, time-bound reported area counts. | Select an actual borough feature or accessible list entry. |
| Borough | Versioned authoritative NYC borough polygons (e.g. NYC Planning), reviewed identifier/label crosswalk. Show regional totals before the basemap legend. | Offer q1 matching time/category/borough only for a **reported-borough** cohort; do not imply polygon membership. |
| Neighborhood | Choose a documented unit/vintage (e.g. NYC Neighborhood Tabulation Areas); it is not synonymous with a community board. | Require an approved aggregate keyed to the same boundary ID/vintage and denominator. No client-side assignment of request points. |
| Street / local area | Real licensed street centerlines, land, water, parks and buildings with source attribution. Streets provide orientation, not incident locations. | A selected **approved aggregation** can eventually open matching allowlisted records using a server-validated aggregate key and identical filters. Require suppression/disclosure policy and new record-filter support; q1 currently lacks neighborhood/local-area keys. |

Before shipping maps, record source, permitted use, vintage, CRS/reprojection, attribution, level-of-detail and accessibility alternatives for each layer. No decorative geometry masquerading as NYC. Keep individual point layers, coordinate outputs, radius controls and q5 calls **off**; a basemap is not clearance to disclose request locations. No benchmark figures until Member 3 has measured an approved cohort.

## Run and verify

Follow the root README's loopback ownership checks and start the existing API with `--no-access-log`. From the root:

```sh
npm --prefix frontend ci
npm --prefix frontend test
npm --prefix frontend run build  # strict tsc, including tests, then Vite
npm --prefix frontend run dev
```

Open `http://127.0.0.1:5173/#/explore`. Test keyboard navigation, back/forward, narrow widths, and failure/empty/loaded states separately. `frontend/tests/` alone contains synthetic HTTP responses; the production bundle imports none. This phase's live proxy smoke saw `reachable / available / empty`, 0 accepted, null time range. That observation is **not** an app constant. Tests cover cancellations, scoped facet refusal, exact counts, clipped and invalid windows and accessible navigation. Next implement the facet/aggregation contracts with M3, then the first q4 table/chart and q1 search/detail; don't block those designs on a real data load or pretend the ETL and spatial gates have cleared.
