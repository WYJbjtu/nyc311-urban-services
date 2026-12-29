# Final integration validation · CityQuery Member 4

Local run, 2026-11-24 UTC, branch `feature/m4-backend-api`, base HEAD `f28b476`, **uncommitted working tree**. This record supplements the historical pilot/scale reports; it does not change them. The system under test was the existing Alpine `nyc311-platform` Compose `db`, published on `127.0.0.1:15439`, database `nyc311` on its project volume. Runtime connection checks compare Compose ownership and cluster identity before admitting pooled reads. No generic PostgreSQL connection, schema upgrade, upstream 311 request page, production fixture or dual-layout trial was needed.

## Repository-only delivery check

A clean export of the final source, lockfiles, licensed assets and aggregate evidence was tested separately from the installed edition, with no `.env`, Compose override, database, campaign files or prebuilt frontend. The locked Python install succeeded; Ruff lint and formatting passed, and pytest reported **93 passed, 17 live-DB tests skipped**. A clean npm install on Node 24, **25 frontend tests**, strict TypeScript and the Vite production build all passed. The build emitted both self-hosted fonts. In-process checks loaded the real built assets and the pinned Lab receipts in both profiles. The shared app reported `local_review: false` and returned 404 for the neighborhood route; only the review app registered it. These checks did not repeat any acquisition, DB integration run, layout trial, browser/tile test or live tunnel check.

## Earlier checks on the installed edition

| Check | Result |
|---|---|
| Python environment and static checks | `uv sync --locked`, Ruff lint and format passed; no Python dependency change. |
| Offline pytest | **81 passed, 15 integration skips**. Includes pinned evidence, public boundary properties/crosswalk, hash mismatch refusal. |
| DB-enabled pytest | **96 passed**. Synthetic records existed only in newly created project `nyc311_m1_test_…` DBs; no adoption/reset of production data. Includes ties/keyset restart, exclusion counts, 366-day guard, privacy, nulls, empty cohorts, district/borough mismatch, lower/upper time edges and report limits. |
| Alembic | `0001_nyc311_snapshot (head)`; `alembic check`: no new upgrade operations. |
| Frontend | `npm ci` from lockfile, **16 tests passed**, strict TS and Vite production build passed. Main JS 432.42 kB / 132.58 kB gzip; CSS 30.90 / 10.57 kB. Geography and fonts are separate static assets. |
| Original API contracts on real facts | **17/17 cases**, real pool/in-process ASGI with independent SQL, 1 warmup + 5 measured calls each. Preserved original **16/17** receipt and the diagnostic. |
| Extended HTTP routes | **49/49 cases completed**, 1 warmup + 3 measured loopback calls each. October city, ten-month Bronx, Bronx 201/popular category, and rare category in Queens; separate full-window latency probes; combined exact filters, first/next page, detail and signed-scope refusal. |
| Real browser | Headless Chromium with real Vite proxy/API/DB. Four workflows; desktop 1440×980, laptop 1280×800, tablet 820×1180, phone 390×844. All four pages on desktop/phone, Explore additionally on laptop/tablet. **13 screenshots**, no body overflow in tested frames, no uncaught page errors. Verified both Source font families loaded. |
| Performance instrumentation | 4 parity-checked board cases, controlled generic/custom plan comparison, plus 12 atlas/query plan cases. **11 completed full three-trial series; the ten-month all-city regions series canceled after one trial**. Retained stop, no median. These are not browser or HTTP timings. |
| Integrity | Same 3,022,059 facts; observed creation bounds 2024-12-31 18:00:00 to 2025-10-31 23:59:58; ordered digest `9767c5876521e37918c8ccc4ec73224f`. Nine existing application-table indexes, zero candidate indexes, no surviving test DBs. 14 original evidence file hashes unchanged. Budget still 3,427,142 charged / 578 attempts / 72,858 unused. |

### Correctness detail

`scripts/validate_member4.py` uses a verified read-only connection for the independent reference. It groups facts and joined exact labels separately from the application queries, computes closed/eligible/missing/reversed/over-year counts and the median in **seconds then converts to hours**, checks summary percentages, compares regional partitions/totals and agency/category cells, and checks the profile arrays and complete facets. Independent ordered IDs across two combined-filter pages check that keyset continuation neither duplicates nor skips a returned row. Changed signed scope and wrong-borough district both return 422. IDs, oracle rows, parameters containing IDs and precise locations are **not** in the evidence. The three full-city wide HTTP probes are timings, not three further independently computed wide medians. Fixture cases exercise conditions which may be rare on the accepted population, without inserting anything in `nyc311`.

`frontend/scripts/inspect.mjs` entered the Bronx by keyboard, selected district 201, zoomed to real street context, switched layers, hid/restored the panel and followed View requests. It checked page continuation, a detail dialog and Escape, browser Back, draft vs applied borough/problem filters, all six analysis views, sort direction, chart/table and a CSV download. It selected the candidate index and broad query in Lab and opened the redacted plan. The city view had **five interactive polygons and 12 loaded raster tiles** in the final desktop capture. Separate injected *browser-only* boundary failure/retry and timeout responses exercised honest unavailable states; these are not failed DB measurements. Earlier inspections caught colliding place labels and crowded map controls; stable cartographic anchors and responsive controls replaced them. Narrow tables scroll locally rather than expanding the page. Screenshots (including allowed identifiers) remain private in `.local/m4/screens/`.

### Reproduction

Read [AGENTS.md](../AGENTS.md) and check Git and local ownership first. Keep `.env`, the existing Alpine override, DB volume and private campaign state intact. In this checkout the installed database needs **no migrations or data setup**. From the root:

```sh
git status --short --branch
docker context show
docker compose config --quiet
docker compose ps db
docker compose port db 5432
uv sync --locked
uv run --locked ruff check .
uv run --locked ruff format --check .
uv run --locked pytest
NYC311_TEST_DB=1 uv run --locked --env-file .env pytest
uv run --locked --env-file .env alembic current
uv run --locked --env-file .env alembic check
npm --prefix frontend ci
npm --prefix frontend test
npm --prefix frontend run build
git diff --check
```

Start the two loopback servers from the [README](https://github.com/WYJbjtu/nyc311-urban-services/blob/f15d73158f6913f96117943d42e1f007f7923b7c/README.md) with no access log. If the API was already running without reload before a backend change, restart **that owned process only**. To reproduce browser checks with an installed compatible Chromium:

```sh
CITYQUERY_BROWSER_PATH=/absolute/path/to/chrome node frontend/scripts/inspect.mjs
```

`playwright-core` does not automatically download a browser. Real tile checks need interactive access to the provider; report unavailable imagery rather than synthesizing it. For serial real-data HTTP/ASGI/EXPLAIN commands, exact timer definitions, spreads and the retained timeout, see [application query performance](application-query-performance.md). The shareable receipts are [application](evidence/member4-application-v1.json) and [plans](evidence/member4-query-plans-v1.json); neither contains request rows or raw plans. Do not publish `.local/` screenshots or logs.

### Limits of this validation

This is a bounded local acceptance run, not soak/load testing, formal screen-reader certification or cross-browser/device certification. There was no Safari, Firefox, Windows-native or public deployment trial; snapshots are per HTTP call, not a transaction spanning browser navigation. The historical feed was not transactionally frozen. The resource-stopped 3M layout tier was **not** rerun. The five-second timeout, public radius prohibition, exact-location restrictions and no-commit/no-push constraint remain in effect.
