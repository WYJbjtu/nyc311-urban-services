# NYC 311 read API v1 — client contract

Local development only. Base path `/api/v1`. All operations are `GET` and return JSON. Machine-readable parameter and success-response schemas: `/openapi.json` (interactive `/docs` directly on FastAPI). No API action loads data, starts Docker, migrates, or runs a benchmark. The API serves **the local accepted snapshot**, not the entire publisher dataset.

## Process, readiness and metadata

- `GET /health` (outside v1): `200 {"status":"ok"}` indicates only that the process is responding. No credentials, DB socket or schema required.
- `GET /api/v1/ready`: lightweight check, not a row count. `database` describes availability to this API (including verified ownership, pool access and its timeout budget), not host-global server health. `schema_state` checks the reviewed revision, four relations and sole feed registration, not a full Alembic drift check on every read.

| HTTP | `database` | `schema_state` | `dataset` | Client meaning |
|---|---|---|---|---|
| 503 | `unavailable` | `unknown` | `unknown` | No usable verified connection/read; do not display zero records. |
| 503 | `reachable` | `unavailable` | `unknown` | Schema/registry unavailable or incompatible. No auto-migration. |
| 200 | `reachable` | `available` | `empty` | Valid empty database. Render an empty state. |
| 200 | `reachable` | `available` | `loaded` | At least one accepted fact, not a completeness or DQ certification. |

- `GET /api/v1/dataset`: exact accepted fact count (including facts with no creation time), feed identity/URL, min/max non-null creation time, max original observation instant and max database ingestion instant among accepted facts. The last two can come from different rows; they do **not** mean the feed is complete through that date or that ETL succeeded recently. Exact global metadata may time out on a large install: handle 503, do not continuously poll it. Use `/ready` for polling.

Historical empty-install example (fields shown below predate the additive `coverage` object); **not the current local population**:

```json
{
  "source_key": "nyc-open-data:erm2-nwe9",
  "dataset_url": "https://data.cityofnewyork.us/d/erm2-nwe9",
  "accepted_count": 0,
  "min_created_at": null,
  "max_created_at": null,
  "latest_observed_at": null,
  "latest_ingested_at": null,
  "radius_search": "unavailable_pending_crs_and_disclosure"
}
```

**Time and labels:** `created_at`, `closed_at`, `resolution_action_updated_at`, creation bounds and calendar buckets are floating ISO wall times. Don't use `new Date(value).toISOString()` or label them UTC. Only `_observed_at` / `_ingested_at` are offset-bearing instants. Preserve exact strings, case, leading zeros, SQL null and literal labels such as `UNKNOWN` or `Unspecified`. `external_request_id` is publisher text. `request_id` is the stable internal bigint, **serialized as a decimal string** for JS; use it in paths/React keys without `Number()` conversion.

## Search, detail and lookup

`GET /api/v1/requests` (q1):

| Query parameter | Contract |
|---|---|
| `start`, `end` | Both required. Source creation time in `[start,end)`. `YYYY-MM-DD` means midnight; optionally `T` or space + `HH:MM[:SS[.ffffff]]`. No offset, epoch or `Z`. Require strictly increasing, at most **366 days**. Missing creations aren't in the cohort. Same rules for analytics. |
| `agency_code`, `category_label`, `status`, `borough`, `channel` | Optional exact equality filters, combined with AND; omit for all (including missing), no magic `Unknown`/`null` filter. `borough` matches `administrative_area`, `channel` matches `submission_channel`. Nonblank without NUL, max 512 characters. Use `URLSearchParams` for proper encoding. |
| `district` | Optional **regular community district code**, e.g. `201` requires `borough=BRONX`. Matched to exact reported board **and** borough; invalid/cross-borough codes → 422. Not inferred from coordinates. |
| `limit` | Optional, default 50, range **1–100**. |
| `cursor` | Optional opaque string only from the previous response. Use with the **same normalized window, filters and limit**; no separate `last_time` or `last_id`. |

Result: `{ "items": RequestSummary[], "next_cursor": string|null }`. Sort by `(created_at DESC, request_id DESC)`. A lookahead row determines whether more exist. Each token authenticates the **last delivered** time/ID and search scope. Edits, missing components, wrong search/limit, invalid encodings, and tokens from a previous server process are rejected (422); restart from page one. Tokens work in one local worker. Each HTTP call gets its own database snapshot: **paging is not a frozen multi-request snapshot**. A concurrent correction can move a row between pages. No offset, total-page estimate or guarantee of historical status.

`RequestSummary` keys (all present):

- `request_id`, `external_request_id`: string, non-null.
- `agency_code`, `agency_display_name`, `category_label`, `status`, `administrative_area`, `submission_channel`: string or null. Display name is reviewed at code level, not inferred from a request.
- `created_at`, `closed_at`: wall-time string or null (creation non-null on search hits). Missing close is not zero duration.
- `district: int|null`, `problem_detail: string|null`, `detail_withheld: bool`. Only reviewed categorical descriptors are returned; distinguish withheld text from a missing value. No raw board text in request results.

`GET /api/v1/requests/{request_id}`: positive ID up to `9223372036854775807`. Returns the same summary fields plus `reported_agency_name: string|null` and `resolution_action_updated_at: wall-time|null`; not limited to rows in a search window. Missing fact → 404. No street/ZIP, descriptive narrative, raw staging/provenance payload, coordinate or exact distance.

`GET /api/v1/agencies` and `GET /api/v1/categories`: dictionary keys in exact ascending DB key order (not frequency or an imputed missing bucket). Optional `limit` 1–100, default 100; optional `after` is the last key from the preceding page, same label validation as search. Both return `{ "items": […], "next_after": string|null }`. Pass `next_after` unchanged to retrieve more. Agency item: `{agency_code: string, display_name: string|null}`; category item: `{category_label: string}`. A category label is not standardized across problems; missing agency/category on a fact is legitimate.

## Analytics

Every report requires `start` and `end` as above. Result: `{ "items": […], "truncated": boolean }` (plus `duration_basis` on closure). First **500 ordered groups** maximum; `truncated` means there were more, not that the rest had zero count. SQL aggregates the cohort before limiting groups. Use narrower windows when necessary. Counts are integers of requests, not population-adjusted rates.

| Path under `/api/v1/analytics/` | Extra parameters | Item schema and order |
|---|---|---|
| `agency-category` (q2) | None | `agency_code: string|null`, `category_label: string|null`, `request_count: int`. Descending count, then code, label ascending nulls last. Missing groups remain visible. |
| `closure-duration` (q3) | None | `category_label: string|null`, integer counts `all_requests`, `closed_requests`, `eligible_requests`, `closed_missing_date`, `closed_negative_duration`, `other_or_missing_status`, `closed_over_365_days`; `median_close_hours: number|null`. Descending median nulls last, then label nulls last. Top-level `duration_basis: "source_wall_clock_hours"`. |
| `boroughs` (q4) | Optional `borough`, `category_label` | `administrative_area: string|null`, `reported_board: string|null`, `request_count: int`. Area totals with null board unless filtering one borough, then grouped by its reported board. Count desc, area/board asc nulls last. Not a geocoded boundary join. |
| `monthly-volume` (q6) | Optional `category_label` | `month: wall-time` (first of source month), `request_count: int`, `partial_window: bool`, month ascending. Partial refers to clipping by query bounds, **not** feed completeness. Absent bucket is not a proven zero. |

Closure is among currently `Closed` requests with both times and nonnegative wall-time difference, not all requests or elapsed-time SLA. Includes true zero-hour closures. `eligible_requests + closed_missing_date + closed_negative_duration + other_or_missing_status = all_requests`; `closed_over_365_days` is flagged **within eligible**, not subtracted. With no eligible requests median is null. If the whole creation cohort is empty there are **no groups**.

## Verified edition and atlas reads

`dataset.coverage` has `status` (`verified`/`unverified`), `version`, `complete_months` and `partial_months` (first-of-month strings). The verified application edition matches a pinned ingestion receipt, fact count and freshness bounds, accepted part receipts and exact monthly populations in one read transaction. This is not a per-HTTP row-by-row rehash, nor proof of upstream snapshot isolation. Missing/incompatible evidence yields unverified coverage, not a new default month.

Under `/api/v1/atlas`, all cohort routes require the same half-open creation window. Optional `borough,district,category_label` constrain **all** aggregates before grouping. No silent truncation: a group result exceeding 4,096 fails with 503 `group_budget_exceeded` rather than returning an incomplete partition. Empty groups are `[]`; a zero total has null median and closed percentage.

| Route | Result and semantics |
|---|---|
| `facets` | `{items:[{label,secondary,count,district}]}`. Omits the category predicate by design; accepts `borough,district,agency_code,status,channel`. Rank by count; total includes null label, which isn't an option. Search within the returned complete option set. |
| `summary` | `count,closed,eligible,missing_close,negative,other_status,over_year,hours,closed_percent`. Percent = 100 × currently Closed / all; hours = median among eligible. No averaging subgroup medians. |
| `groups/{view}` | `problems`, `agencies`, `areas`, `trends`, `daily`, `weekly`, `cross-tabulation`, `borough-cross`. `label,secondary,count,district`; agency/problem pairs for cross-tabulation or reported borough/problem for borough-cross. Temporal labels are the first source-calendar day of the bucket (Monday for weekly, month start for trends), ascending. Bounds and filters apply **before** aggregation. A weekly label can precede `start`; that row counts only the included days. The API does not fill missing buckets. Agency secondary is curated name or a consistent reported name within the group. Areas change from reported boroughs to boards when borough is selected. Null/other groups retained. |
| `closure` | `{items:[{label,...stats}]}` by exact category, descending eligible median, nulls last. |
| `regions` | `{total:stats,items:[{label,district,...stats}]}` via grouping sets; totals include unmapped areas. District code only for a reviewed match. |
| `profile` | `{problems,agencies,trends}`, three complete grouped arrays in one read transaction for the regional panel. |
| `options` | No parameters. `{statuses,channels,agencies}`: non-null exact filter values; no frequency inference from the current search page. |

`GET /api/v1/lab` has **no parameters** and needs no database. It projects hash-pinned public receipts into typed summaries: named SQL definitions, measured cohort/layout/configuration, bytes, read timings and allowlisted plan-node fields. No query execution, paths, URLs to local files, raw records or raw plans. A missing or altered receipt → 503 `evidence_unavailable`.

Example: `GET /api/v1/atlas/groups/areas?start=2025-10-01&end=2025-11-01&borough=BRONX`. Use `GET /api/v1/requests?start=2025-10-01&end=2025-11-01&borough=BRONX&district=201&limit=25` for the matching regular district. Do not infer this cohort from map bounds.

## Separate local-review neighborhood API

`GET /api/v1/spatial-mode`, no parameters: `{local_review: boolean}`. False on normal dev/shared origins. The routes below are **unregistered (404)** there, not activated by headers, forwarded IP, query parameters, cookies or client route. See [review launch](deployment.md#isolated-neighborhood-review) and [release policy](spatial-disclosure-policy.md).

Under `/api/v1/neighborhood`, statistics and tract context require `start,end,borough,district`. These are offset-free midnight bounds, `start <= created_at < end`, 1–366 days. For the inclusive October 10–16 selection send `start=2025-10-10&end=2025-10-17&borough=BROOKLYN&district=302`. No other filters. Date validity is independent of edition coverage; no snapping, fallback or minimum duration above one day. Exact parent cohort as for `/atlas`, then unique internal spatial membership. Responses on the review origin are `no-store`. These public-polygon coordinates are cartographic, **never complaint coordinates**.

| Path | Result |
|---|---|
| `/boundaries` | **No parameters.** `items:[{code,name,anchor:[lon,lat],geometry}]`: the 197 regular public NTA polygons, independent of occupancy, not a release of suppressed codes. Loaded once on district entry, not per date edit. |
| `/areas` | Published `items:[{code,count}]`; `coverage:{availability,district_total,published,not_located}`. `availability` is `complete`, `partial` or `unavailable`. `district_total` and `published` are observed district requests and the sum of disclosed markers. Both null when there is no coverage or no observed district records in a partial interval. `not_located` combines missing/ambiguous/outside only when disclosable; null is not zero. No suppressed cell list. |
| `/areas/{code}` | Selected summary; recomputes the same eligibility check before reading card statistics. `{code,name,count,availability,leading_problem,closed_percent_band,median_hours}`. `closed_percent_band` is the rounded percentage, nearest five points. Secondary values may be null (withheld, missing or inapplicable, not zero). A well-formed absent/withheld ID gets the **same 404** `area_not_disclosed`. Any ID in a window with no verified coverage gets 404 `no_verified_coverage`. No `request_id`, status counts, category counts or timestamps. |
| `/tract-context` | `{items:[geometry]}`: bounded, generalized public tract outlines intersecting the geographic district, **context only**, ≤256 or fail the budget. No tract aggregate or tract record route. |

Strict input: invalid/mismatched district, non-midnight bound, empty/reversed/over-budget interval, unsupported/duplicate parameters → 422. Missing supporting schema → 503; invalidated/incompatible edition → 503 `spatial_edition_unavailable`. Reads use the verified read-only snapshot and five-second statement budget; a disconnected reader is canceled. Standard `/requests`, `/analytics`, `/atlas`, export inputs and facets **do not accept** `area`, coordinates or polygons. Quick Analysis uses the exact same detail read instead of trying to filter a district report client-side.

## Spatial policy and errors

Dataset metadata explicitly reports radius search unavailable. No public radius route, individual proximity results, point serialization or coordinate filter. q5 is retained as a bounded **internal** adapter for synthetic correctness tests; neither CRS approval nor public disclosure permission is inferred from a non-null DB point.

- Empty search is `200 {"items":[],"next_cursor":null}`. Empty closure report: `200 {"items":[],"truncated":false,"duration_basis":"source_wall_clock_hours"}`. No sample rows are substituted.
- `404 {"detail":"Request not found"}` for a valid but missing fact; `422` for invalid input, unknown/repeated v1 query parameters or unusable cursor. For validation, `detail` may be FastAPI's field-error list or a human-readable string. Do not retry the same invalid cursor.
- Other data endpoints return `503 {"detail":"query_timeout"}` for SQLSTATE 57014, `503 {"detail":"database_unavailable"}` for unavailability/pool exhaustion or `503 {"detail":"schema_unavailable"}`. `/ready` has its own structured 503 above. No SQL, DSN, exception message or raw result is returned on a database failure.
