# CityQuery

CityQuery is a database-driven platform for exploring New York City's 311 service requests. Start with a place and a period: compare reported problems and responding agencies, then inspect the requests behind a district total. The maps, charts and search results use the same PostgreSQL data; no spreadsheet extracts or SQL knowledge are required.

## Project overview

CityQuery turns millions of records into comparable groups without hiding what each number counts. A district total uses the location reported to 311; a neighborhood count requires a verified spatial match. A closure-time median uses only requests with usable dates. Alongside the NYC atlas, reproducible experiments show how storage layout and indexing affect retrieval on the same records.

## Key features

| Workflow | Purpose | Key capabilities |
| --- | --- | --- |
| Explore | Follow requests from city to borough to community district. | Schematic borough and district maps, street-map context, regional statistics, detail cards and temporal trends. The trusted local profile adds neighborhood summaries within a district. |
| Quick Analysis | Compare groups within a selected place and period. | Problem and agency rankings, area comparisons, median closure times, time series and cross-tabulation heatmaps. Export aggregate tables to CSV at supported scopes. |
| Detailed Search | Inspect individual requests. | Combine dates, district, category, agency, status and channel. Browse newest-first with stable keyset pagination (25 records per page) and open record details. |
| Database Lab | Review measured database performance. | Compare normalized and flat layouts, inspect candidate-index results and query plans, and see where measurements stopped. Viewing SQL does not execute it. |

The responsive interface carries place, problem and exact creation dates between district workflows. **District is the finest shared geography.** In trusted local review, **Custom Dates** applies an exact range of 1–366 calendar days to neighborhood counts and the selected card. The map keeps its place when dates change; a withheld result or a period without coverage is not shown as zero. Neither profile exposes complaint points. There is no neighborhood CSV or neighborhood record search.

## System architecture

```mermaid
flowchart TD
    NYC[NYC 311 Open Data] --> Capture[Bounded acquisition] --> ETL[ETL and validation] --> Core[(PostgreSQL core tables)]
    Core --> Match[Offline PostGIS matching]
    DCP[Official NYC boundaries] --> Match
    Match --> Areas[(Spatial associations)]
    Core --> Queries[Read-only query services]
    Areas --> Queries
    Queries --> API[FastAPI] --> UI[React exploration workflows]
    Bench[Benchmark scripts] --> Results[Validated results] --> Evidence[FastAPI evidence endpoint] --> Lab[React Database Lab]
```

District statistics and record searches read the core tables directly. Neighborhood queries use persisted polygon assignments alongside the accepted facts. The API never ingests records, builds spatial tables or launches benchmarks. Database Lab serves hash-verified results even when the database is offline.

## Data pipeline

The loader pages through bounded creation intervals from NYC Open Data's [311 service request dataset](https://data.cityofnewyork.us/d/erm2-nwe9) (`erm2-nwe9`). It verifies page order, counts and SHA-256 digests against a manifest before landing raw rows. Transformation preserves source identifiers and wall times, validates coordinate pairs and resolves dictionary keys. The loader collapses identical duplicates, records conflicts without overwriting the fact, and ignores stale observations. Replaying an accepted page leaves requests unchanged.

| Accepted historical edition | Distinct requests | Coverage by creation date |
| --- | ---: | --- |
| January–October 2025 | 3,018,653 | Ten complete months, reconciled against source counts, distinct keys and acceptance decisions |
| December 2024 | 3,406 | Part of December 31 only; not a monthly total |
| Total installed | 3,022,059 | One historical snapshot, not the current size of the NYC feed |

The app verifies the installed edition before defaulting to October 2025, its latest complete month. Missing coverage is not zero demand. See the [population reconciliation](docs/member2-final-validation.md#completed-2025-campaign-v1).

## Database design

```mermaid
erDiagram
    data_sources ||--o{ agencies : scopes
    data_sources ||..o{ service_requests : identifies
    agencies |o..o{ service_requests : responds_to
    categories |o..o{ service_requests : classifies
    data_sources {
        int source_id PK
    }
    agencies {
        int source_id PK,FK
        text agency_code PK
    }
    categories {
        int category_id PK
        text category_label UK
    }
    service_requests {
        bigint request_id PK
        int source_id FK
        text external_request_id
        text agency_code FK
        int category_id FK
    }
```

`(source_id, external_request_id)` identifies the published request; its internal `request_id` stays stable across corrections. The composite agency foreign key prevents cross-feed assignments. Category references share exact problem labels across agencies. Either reference can be absent without creating a fictitious “unknown” entry.

A B-tree on `(created_at DESC, request_id DESC)` supports date windows and breaks pagination ties. A partial GiST index covers non-null positions. Alembic metadata and the derived `cq_spatial` schema are separate from the four business tables. Storing polygon matches by request ID and boundary edition preserves the reported district and avoids a new point-in-polygon join on each map interaction.

## Performance and evaluation

| Measurement | Result | Comparison or denominator |
| --- | --- | --- |
| [Baseline storage](docs/evidence/scale-1000000-v1.json) | 432 vs. 545 B/request; 20.7% less space with normalization | Tables and indexes for the same one million requests, normalized vs. flat |
| Selective agency search | 2.950 → 0.096 ms | Newest 100 DCWP requests at the 1M tier; median server time, normalized baseline vs. agency-leading index |
| [Neighborhood matching](docs/spatial-neighborhood-matching.md#full-population-reconciliation) | 2,977,346 unique matches | 99.980% of validated points; 98.52% of all accepted requests |
| Spatial matching pass | 57.73 s | Offline matching over the installed population; excludes other build steps |
| Exact-date neighborhood reads (trusted local review) | Map counts: 182.07 ms; selected card: 309.25 ms | Jan–Oct 2025, Manhattan district 12; median of 20 warm, serial loopback HTTP calls per path |

The candidate index helped one selective query and was not retained in the application. The controlled **3M dual-layout trial stopped under swap pressure** without a completed comparison; the 3,022,059-request application database is a separate, populated edition. Neither server timings nor local HTTP measurements establish public internet latency or concurrent throughput.

## Technology stack

| Layer | Technology | Purpose |
| --- | --- | --- |
| Database | PostgreSQL 16, PostGIS 3.7 | Request facts, relational integrity and spatial matching |
| Database access and migrations | SQLAlchemy, psycopg, Alembic | Checked connections, bound queries and explicit schema revisions |
| Backend | Python 3.12, FastAPI, Uvicorn | Read-only HTTP API and production asset serving |
| Frontend | React, TypeScript, Vite | Filter state, navigation and production build |
| Mapping | Leaflet, NYC Planning boundaries, OpenStreetMap tiles | Local outlines and street context |
| Visualization | SVG and HTML/CSS | Trend lines, ranked bars and numeric heatmaps |
| Environment and dependencies | Docker Compose, WSL2, uv, npm | Dedicated database and locked builds |
| Testing | pytest, Vitest, React Testing Library, Playwright Core | Query contracts, components and browser checks |

## Getting started

### Prerequisites and isolation

Run commands from the repository root with Git, Python 3.12, uv (CI: 0.13.6) and Node 24 with npm. For database work use a local Docker engine with Compose v2+. On Windows, use WSL2 for the full Python suite, acquisition and spatial builds. Development commands also support PowerShell with a native checkout and Linux containers. Never share `.venv` or `node_modules` between Windows and WSL.

Before starting services, check listeners with `ss -ltn` (WSL) or `Get-NetTCPConnection -State Listen` (PowerShell); check both hosts with WSL/Docker Desktop. For database work, use `docker context show`, `docker ps -a`, `docker network ls` and `docker volume ls` to confirm the local engine and project ownership. On an unexpected port, container or volume owner, stop setup. Do not switch database, Compose project/file or context.

Install the locked dependencies:

```sh
uv sync --locked
npm --prefix frontend ci
```

### Path A — Review the code and evidence

Start with the [schema migration](migrations/versions/0001_nyc311_snapshot.py), [query services](backend/app/services/) and [benchmark artifacts](docs/evidence/). These checks need no request data or database:

#### Validation

```sh
uv run --locked pytest
uv run --locked ruff check .
uv run --locked ruff format --check .
npm --prefix frontend test
npm --prefix frontend run build
```

Live database tests are opt-in; see the [scratch database policy](docs/schema-handoff.md#run-and-verify). To browse [Database Lab](http://127.0.0.1:5173/#/database-lab), use the two development terminals in Path B with ports 8000 and 5173 free. Omit `--env-file .env` for a database-free API.

### Path B — Run a local development instance

1. **Configure and start the dedicated database.** Check port 15439 before startup. For a fresh volume, the initializer creates a private, Git-ignored `.env` from `.env.example`. For an existing volume, keep the original `.env` and any local Compose override; stop if either required file is missing. Regenerating credentials does not rotate the database password. Avoid generic database URLs, conflicting shell overrides and expanded Compose output. Skip `up` for an already healthy project service.

   ```sh
   uv run --locked python scripts/init_env.py
   docker compose config --quiet
   docker compose up -d --wait --wait-timeout 120 db
   docker compose ps db
   docker compose port db 5432
   ```

   Expect project `nyc311-platform`, service `db`, volume `nyc311-platform_pgdata` and **only** `127.0.0.1:15439` for container port 5432. The migration and API check Compose ownership, mount, database `nyc311`, role and cluster identity; never point them at an unrelated PostgreSQL instance.

2. **Install the schema explicitly on a fresh database.** The migration registers the source, not any requests. An already migrated edition needs only verification (`current` and `check`); do not downgrade it.

   ```sh
   uv run --locked --env-file .env alembic upgrade head
   uv run --locked --env-file .env alembic current
   uv run --locked --env-file .env alembic check
   ```

3. **Start the API and client in separate terminals** with ports 8000 and 5173 free. Terminal 1:

   ```sh
   uv run --locked --env-file .env uvicorn backend.app.main:app --host 127.0.0.1 --port 8000 --reload --no-access-log
   ```

   Terminal 2:

   ```sh
   npm --prefix frontend run dev
   ```

   Open <http://127.0.0.1:5173>. Vite proxies the API to port 8000. `/health` checks process liveness only; `/api/v1/ready` checks database readiness and `/api/v1/dataset` describes the installed edition. Stop each dev server with Ctrl+C. If needed, `docker compose stop db` stops only the project database and retains its volume.

### Path C — Use the populated application edition

Git reproduces the software and empty schema, not the historical database. The full analytical workflows require a verified accepted edition; neighborhood review also requires its matching spatial build. The private captures, ledger and database volume are not on GitHub. A fresh download from a changing source cannot guarantee the same observations.

#### Reproducing the data work

Ingestion is **not a startup step**. Consult the [bounded ETL instructions](etl/README.md), [acquisition and reconciliation runbook](docs/scale-execution.md) and [spatial build procedure](docs/spatial-neighborhood-matching.md#ownership-version-and-refresh) before planning separate, authorized offline work. A new acquisition requires an explicit per-run budget and capacity checks. Never recreate a lost ledger, bypass a failed check or rebuild an installed edition just to view it. Keep bulk records in approved project-local storage and publish reviewed aggregates only.

## Deployment

Compose manages PostgreSQL/PostGIS on its dedicated volume. A separate FastAPI process serves the built React client and API on one HTTP origin. Run `npm --prefix frontend run build` first and verify the intended listener is free.

**Standard profile · `127.0.0.1:18731`.** District-level access; no neighborhood routes. Start in the foreground:

```sh
uv run --locked --env-file .env python -m scripts.cityquery start
```

Stop with Ctrl+C or `uv run --locked python -m scripts.cityquery stop` from another terminal in the same checkout.

**Trusted neighborhood review · `127.0.0.1:18732`.** Start separately and stop with Ctrl+C in its own terminal:

```sh
uv run --locked --env-file .env python -m scripts.neighborhood_review
```

Never forward the review listener, database or dev ports. Stopping the web server leaves the volume intact; never remove it to restart. See the [deployment guide](docs/deployment.md) for preflight and access controls.

## Repository structure

```text
backend/app/   FastAPI routes, contracts, database access and query services
frontend/      React client, geographic assets and UI tests
etl/           Bounded acquisition, transformation and reconciliation
benchmarks/    Paired layouts, SQL workloads and measurement tools
migrations/    Alembic environment and schema revision
scripts/       Local launchers, spatial builder and verification tools
tests/         Backend, schema, pipeline and evidence tests
docs/          Technical guides and reviewed aggregate evidence
compose.yaml   Dedicated database service and persistent volume
```

## Documentation

| Subject | Guides |
| --- | --- |
| Application | [User guide](docs/frontend-user-guide.md) · [API contract](docs/api-contract.md) · [Frontend architecture](docs/frontend-architecture.md) · [Design system](docs/design-system.md) |
| Database and ingestion | [Database foundation and profiling evidence](docs/member1-database-foundation.md) · [Full ER diagram](docs/erd.md) · [Schema design](docs/schema-design.md) · [Migration and refresh contract](docs/schema-handoff.md) · [ETL and acquisition](#reproducing-the-data-work) |
| Performance and geography | [Layout and index evaluation](docs/member3-performance-evaluation.md) · [Application query performance](docs/application-query-performance.md) · [Spatial matching](docs/spatial-neighborhood-matching.md) · [Map sources](docs/map-data-sources.md) · [Disclosure policy](docs/spatial-disclosure-policy.md) |
| Deployment and reproduction | [Local environment](#prerequisites-and-isolation) · [Launch profiles](#deployment) · [Validation procedures](docs/final-integration-validation.md) |

## Limitations and future directions

NYC's service taxonomy and finite coverage limit comparisons. Some requests lack usable coordinates; Neighborhood Tabulation Areas are statistical boundaries, not definitive neighborhood identities. Closure medians use recorded wall-clock time for eligible, currently closed requests, not elapsed-time service guarantees. Street detail depends on external tiles. Suppression within a neighborhood query does not protect against comparing overlapping queries, hence the local-only restriction.

Future work could evaluate incremental refresh, mappings for additional cities, concurrent workloads and operational monitoring. Broader spatial access would need an audited disclosure policy and a separate deployment evaluation.

## Contributors

| Contributor | Area |
| --- | --- |
| HE Ying | Database design and relational modeling |
| WANG Yucheng | Data acquisition and ETL engineering |
| LI Ye | Database performance evaluation |
| WANG Yijie | Full-stack application development, spatial database engineering and system integration |

CityQuery was originally developed as a collaborative database systems project at City University of Hong Kong.
