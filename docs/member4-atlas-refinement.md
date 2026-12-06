# Explore and Quick Analysis refinement

The original district-only plates and validation below remain the shared deployment baseline. For the separately implemented local-review street plate, see [Neighborhood review delivery](#neighborhood-review-delivery).

## Reading the three plates

1. **City / boroughs.** A tile-free SVG plate fits the five actual DCP outlines into a north-up local projection. Coastlines are generalized at display scale; shared vertices stay fixed. Water remains negative space. Seven small line drawings orient the reader across the boroughs and harbor. Hover or focus strengthens the outline and lifts it one pixel; press lifts it two. Reduced-motion settings retain the outline but remove motion. Region labels, not landmarks, take visual priority.
2. **Borough / districts.** The same projection fits the selected borough outline and regular district polygons. Numbers here identify **districts**, not volumes. Parks and special areas outside the regular district crosswalk remain context, not clickable statistical regions. Label placement reserves symbol and text bounds, tries alternate positions, then omits a label if necessary. Narrow plates show fewer secondary labels. Native region selectors still work. Both levels say **schematic map · not for navigation**.
3. **District / street context.** Only this level mounts Leaflet and requests attributed OSM tiles. Each numeric badge represents the **entire approved reported district** for the applied date/category scope. Its fixed anchor is calculated from the public polygon, never from requests. Nearby district totals can appear when panning. Click a badge or activate it with the keyboard: a nonmodal card shows district name, requests, leading reported problem, currently closed percentage and eligible median closure hours. Opening it does not change the route. **View requests** and **Open in Quick Analysis** transfer the marker's exact borough/district and filters. Closing the card returns focus to its marker. No point, address, ZIP, narrative, radius or subdistrict grouping has been added.

See the [landmark register and sources](map-data-sources.md) for the NYC Parks property IDs, NPS and USCG references, derived anchors, projection and usage limits. Public landmarks are not clickable count markers and are not assigned to complaint districts.

## Reading the charts

Explore's **Recent trend** follows the summary metrics: daily through 45 selected days, Monday-start weekly beyond that. Quick Analysis has a **Trend snapshot** below its metrics with an interval toggle (weekly available for selections of at least seven days). Both read exact database groups with the same half-open wall-time predicates as the reports. A clipped bucket counts only the portion selected. An absent group in fully verified coverage can be zero; an unobserved period stays unknown. Open dots mark partial periods, lines break at unknown values. Pointer inspection and keyboard arrows/Home/End expose exact period counts.

The fuller **Trends** tab keeps its monthly table, coverage, change and CSV; Chart now uses a line rather than columns. The Explore monthly profile uses the same renderer. **Cross-tabulation** preserves exact numbers, null groups, hidden-column totals, column paging and export. Agency × problem is the default; citywide scopes can switch to borough × problem. Columns start with the highest totals; four muted positive shades use a common square-root scale across the entire matrix, with zero separate. Smaller screens scroll within the table; the row label stays pinned. Rank charts remain bars. No changes to the six analysis tabs, main heading or apply/reset model.

## Validation record

- `uv sync --locked`, Ruff lint/format, offline pytest **81 passed / 15 opt-outs**, DB-enabled pytest **96 passed**. Scratch-only integration assertions check cross-year Monday labels, exact district/category predicates, null groups and borough/problem cells. Five-second statement limit unchanged.
- `npm --prefix frontend ci`, frontend tests **21 passed**, strict TypeScript and Vite production build passed. New coverage includes partial/zero/gap buckets, cross-year weeks, month edges, point-in-polygon label placement including holes, and collision fallback.
- `scripts/check_atlas_refinement.py` compared **every returned daily bucket, weekly bucket and borough/problem cell** to independent SQL and calendar arithmetic in three cohorts: October city **336,697**, October Bronx district 201 / HEAT/HOT WATER **612**, Dec 31–Jan 7 city **93,981**. No new 311 source reads or app DB writes.
- Real Chromium: **1440×980, 1280×800, 820×1180, 390×844**. Traversed city → Bronx → district 1, checked zero external tile requests before the local level, hover/reduced-motion behavior, loaded local tiles, click-without-navigation, close/reopen, filter-preserving card actions, daily/weekly and monthly lines, heatmap and overflow. October district 201 card showed **3,889**, HEAT/HOT WATER, **99.54%** closed, **9.6 h** median. A separate keyboard check opened neighboring district 2 without changing district 1's route and then opened Detailed Search scoped to **202**. Inspected the actual screenshots. An additional 18 schematic layouts (city and all five boroughs at three widths) had no overlapping visible text pairs. Existing four-workflow browser regression also passed.
- **Private screenshots:** `.local/m4/refinement/screens/{desktop,laptop,tablet,mobile}-{city,borough,local-card,snapshot,analysis-page,monthly,heatmap}.png` (28 images). `checks.json` sits beside them. `.local/m4/refinement/regression/` holds the separate regression captures. They are not public evidence. With both local servers running, use `CITYQUERY_BROWSER_PATH=/absolute/path/to/chrome node frontend/scripts/inspect-refinement.mjs` to reproduce, or `uv run --locked --env-file .env python -m scripts.check_atlas_refinement` for SQL parity.

## File scope and limits

- Cartography: `frontend/src/analysis/{cartography,landmarks}.ts`, `frontend/src/components/{AtlasMap,SchematicMap,LocalMap}.tsx`.
- Charts/UI: `frontend/src/analysis/timeSeries.ts`, `frontend/src/components/Trend.tsx`, `frontend/src/pages/{Explore,Analysis}.tsx`, `frontend/src/{main.tsx,atlas-refinement.css}`.
- Aggregate interface: `backend/app/services/atlas.py` adds `daily`, `weekly`, `borough-cross` to the existing grouped read. No new spatial endpoint, index, migration, ETL or benchmark change.
- Checks: `tests/test_api_database.py`, `frontend/tests/refinement.test.ts`, `scripts/check_atlas_refinement.py`, `frontend/scripts/{inspect,inspect-refinement}.mjs`. Documentation: this report, `docs/{api-contract,map-data-sources,frontend-user-guide,frontend-architecture}.md`.

The plates are orientation aids, not navigation maps. No below-district count geography is approved. Real street tiles still depend on the external provider. Browser checks were Chromium viewport tests, not device, cross-browser, accessibility or concurrency certification. The previously documented all-city percentile cost still applies; this refinement did not rerun layout experiments or change database design.

## Neighborhood review delivery

The local review **replaces** district badges, not the schematic maps, the district statistics panel or its time series. Enter a regular district with all problems. The original single-complete-month release has been superseded by [exact custom-date support](spatial-neighborhood-matching.md#correctness-checks) on the isolated review origin. Quiet NTA outlines and small rectangular counts sit above the street basemap. Anchors are public polygon points-on-surface (all 262 remained covered after the rendering-coordinate round trip). The index includes every published area even if its anchor is offscreen or overlaps a higher-priority badge. Neither suppression nor collision means zero. Selection takes priority in label placement, emphasizes the polygon and opens a nonmodal summary without recentering, zooming or changing route. On phones the card sits below the map so the highlight remains visible. Census tract outlines appear at zoom 16 and stay until zoom drops below 15; they never carry counts. OSM availability still determines street detail.

The summary and its **Open in Quick Analysis** action share the same small-area API, dates and reported district. Not-disclosed metrics stay unavailable. **View district requests** removes the spatial scope explicitly: those are district records, not records from the selected neighborhood. Selecting the whole-district analysis option restores the original category selector, six views, daily/weekly snapshot, monthly line, heatmap and table/chart/CSV. The ordinary shared origin still uses the existing district street map. No change to the approved SVGs, landmarks, lift interactions or time-series code.

**Evidence:** [population reconciliation and independent SQL](spatial-neighborhood-matching.md), [source pins](map-data-sources.md#analytical-boundaries-for-local-neighborhood-review), [costs](application-query-performance.md#neighborhood-review-edition), [privacy and pending approval](spatial-disclosure-policy.md), [API](api-contract.md#separate-local-review-neighborhood-api), [local launch](deployment.md#isolated-neighborhood-review). `uv sync --locked`, Ruff check/format, `git diff --check` passed. Offline pytest **93 passed, 17 opt-outs**; guarded DB-enabled suite **110 passed**, including scratch PostGIS and reader timeout/disconnect recovery. Locked npm install, **25 frontend tests**, strict TypeScript and Vite production build passed.

**Browser:** real built single origin, Chromium at 1440×980, 1280×800, 820×1180 and 390×844. Checked city → Brooklyn → district 2, no street tiles on schematics, multiple non-overlapping badges, area selection/highlight, fixed map position, selected card and district vs NTA navigation. Confirmed returning to whole-district analysis restores weekly snapshot, monthly chart and heatmap. Tested deeper tract context, no page errors and no document overflow. Private screenshots: `.local/neighborhood/screens/{desktop,laptop,tablet,mobile}-{city,borough,neighborhoods,card,tract-context,analysis}.png` (**24**). To reproduce use `node frontend/scripts/inspect-neighborhood.mjs` with the isolated origin running; set `CITYQUERY_BROWSER_PATH` to the installed compatible Chromium if needed. Do not publish these screenshots or interpret viewport checks as cross-browser, accessibility or remote-disclosure certification.

### Original neighborhood installation inventory

Paths below are relative to the repository root. This is the delta of this task, **not** the full Member 1–4 working-tree diff. No changes under `etl/`, `benchmarks/`, `migrations/`, the approved static geography, Compose or the tunnel. No Git actions beyond inspection; no replacement of the shared server.

```
pyproject.toml
uv.lock
backend/app/api/neighborhood.py
backend/app/api/v1.py
backend/app/schemas/neighborhood.py
backend/app/services/neighborhood.py
backend/app/services/spatial_version.py
scripts/build_neighborhoods.py
scripts/check_neighborhoods.py
scripts/neighborhood_review.py
scripts/spatial_sources.py
frontend/scripts/inspect-neighborhood.mjs
frontend/src/App.tsx
frontend/src/analysis/neighborhood.ts
frontend/src/api/client.ts
frontend/src/api/neighborhood.ts
frontend/src/atlas-refinement.css
frontend/src/components/AtlasMap.tsx
frontend/src/components/LocalMap.tsx
frontend/src/components/NeighborhoodMap.tsx
frontend/src/components/useStreetMap.ts
frontend/src/pages/Explore.tsx
frontend/src/pages/NeighborhoodAnalysis.tsx
frontend/tests/neighborhood.test.ts
tests/test_neighborhood.py
tests/test_production.py
docs/api-contract.md
docs/application-query-performance.md
docs/deployment.md
docs/map-data-sources.md
docs/member4-atlas-refinement.md
docs/spatial-disclosure-policy.md
docs/spatial-neighborhood-matching.md
```

Outside Git: pinned geographic input archives/metadata, private measurements/logs/screens in `.local/neighborhood/`, normal ignored build/dependency caches, and derived tables/indexes/statement-level invalidation triggers in the project database. The Python lock change adds PyShp for **offline reference shapefile import**, not a runtime geocoder or request feed.

## Custom dates delivery

**Reproduction and fix.** With a card open in Brooklyn District 2, applying October 10–16 in Chromium removed the card and every marker. The global selector had already produced the correct day-after end; Explore and Quick Analysis separately rejected anything but one verified whole month. The API model required first-of-month bounds, the edition check required an exact month match, and both SQL queries used month equality. The district component was also keyed by the entire scope and the NTA polygons came only from the published-count response. Changing dates thus destroyed the map, selection and boundaries even before considering suppression.

The review now separates stable public shapes from releasable numbers. The selected geography owns the map instance; the applied hash scope owns all statistic reads and links. No numeric result survives a changed query key. A selected area retains its name and outline when absent/withheld; a district is never substituted for it. The common 366-day budget and supported all-problems scope remain. See [coverage and parity](spatial-neighborhood-matching.md#correctness-checks), [privacy limitations](spatial-disclosure-policy.md) and [timed plans](application-query-performance.md#exact-custom-date-reads-installed-3022059-fact-edition).

**Original feature validation:** locked Python and npm installs; 112 DB-enabled backend tests, 95 offline passes with 17 DB opt-outs, 31 frontend tests, strict TypeScript, production build, Ruff lint/format and `git diff --check`. Real loopback Chromium at 1440×980, 1280×800, 820×1180 and 390×844: open-card refresh, preserved pan/zoom/outline, delayed obsolete response, invalid draft, map and card failure/retry, partial/unavailable/suppressed states, hash history, exact links, loaded OSM tiles and no page errors or horizontal overflow. Full SQL parity: 40 district/interval pairs and all 120 released cards. No new source records, spatial build, schema/index changes, shared-server restart or tunnel operations.

**Final integration on `59f985b`:** 101 offline Python tests passed (17 database opt-outs); all 118 passed with the guarded database fixtures enabled. All 31 frontend tests, the strict TypeScript/Vite build and Ruff checks passed. Chromium exercised all four workflows and an exact-date card change against the built client and the two in-process FastAPI profiles with the verified database. External tiles were blocked for this check; no HTTP listener or tunnel was started. Four additional read-only SQL-to-API comparisons covered a single day, a week, partial coverage and an unavailable interval. No performance trial or spatial build was repeated.

### Custom dates changed-file inventory

Repository-relative paths (28 files, including two new read-only validation scripts):

```text
backend/app/api/neighborhood.py
backend/app/schemas/neighborhood.py
backend/app/services/neighborhood.py
docs/api-contract.md
docs/application-query-performance.md
docs/deployment.md
docs/member4-atlas-refinement.md
docs/spatial-disclosure-policy.md
docs/spatial-neighborhood-matching.md
frontend/scripts/inspect-neighborhood.mjs
frontend/src/App.tsx
frontend/src/analysis/dates.ts
frontend/src/analysis/neighborhood.ts
frontend/src/analysis/scope.ts
frontend/src/api/client.ts
frontend/src/api/neighborhood.ts
frontend/src/api/snapshot.ts
frontend/src/components/AtlasMap.tsx
frontend/src/components/Filters.tsx
frontend/src/components/NeighborhoodMap.tsx
frontend/src/pages/Explore.tsx
frontend/src/pages/NeighborhoodAnalysis.tsx
frontend/tests/neighborhood.test.ts
scripts/check_neighborhood_dates.py
scripts/check_neighborhoods.py
scripts/profile_neighborhood_dates.py
tests/test_neighborhood.py
tests/test_production.py
```
