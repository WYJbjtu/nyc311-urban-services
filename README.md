# NYC 311 Urban Service Request Database Platform

Track 1 database application project. This project provides a PostgreSQL/PostGIS development database, an explicit NYC 311 schema migration, a read-only [NYC snapshot API](docs/api-contract.md), a database-independent FastAPI liveness endpoint and the CityQuery NYC 311 atlas. Startup does **not** run migrations or ingest requests.

**Open [Explore](http://127.0.0.1:5173/#/explore)** after starting the two loopback servers below. Select a borough, choose a community district, then **View requests** to inspect that same cohort. Quick Analysis compares six views of an applied selection; Database Lab explains the evidence behind the database design. [User guide](docs/frontend-user-guide.md) · [Map sources and disclosure](docs/map-data-sources.md) · [Final implementation report](docs/member4-final-report.md).

The accepted local edition has **3,022,059 distinct requests**: 3,018,653 in the ten reconciled January–October 2025 months and 3,406 in partial December 2024. Default: **October 2025**, not today's month. The UI verifies the installed edition before using its completeness claims. Do not reinitialize or acquire pages to start the app.

## Course reviewer guide

- **Review the database foundation.** The [Member 1 contribution and evidence guide](docs/member1-database-foundation.md) links the source profile, ER diagram, field mapping, schema revision, indexes and verification tests. It separates database design from later ingestion, benchmarking and application work.
- **Verify a clean checkout.** Follow [prerequisites](#prerequisites-and-isolation), then see [schema installation](#install-the-nyc-311-schema-explicit) and [validation](#validation). The tests and Database Lab's aggregate evidence do not require the team's historical 311 records. With [both dev servers running](#start-locally-wsl-or-powershell), open [Database Lab](http://127.0.0.1:5173/#/database-lab); it needs the API but not a loaded database.
- **See the populated workflows in the course video.** Use the video link in the final course report for the installed historical edition. A fresh checkout cannot restore that edition; Explore, Quick Analysis and Detailed Search in the accepted-edition UI require a verified edition. See [what can be reproduced from Git](#reproducing-the-data-work); do not download the full dataset to review the code.

## Prerequisites and isolation

Use Python **3.12**, uv (CI: **0.13.6**), Node **24.x** with npm, Git and Docker with Compose v2+ (`docker compose`). Check `uv python find 3.12`, `uv --version`, `node --version`, `npm --version`, `docker version`, `docker compose version`. If anything is missing, stop and arrange installation with the developer; don't change global settings. The first sync, install and image pull need registry access. Dependency graph and hashes are tracked in `uv.lock` and `frontend/package-lock.json`.

- **WSL2:** keep the checkout under `~/projects`, use WSL-installed uv/Node and a Linux Docker engine or Docker Desktop with integration enabled for that distro. Run everything from that shell.
- **Native Windows:** use PowerShell in a Windows checkout with Windows uv/Node and Docker Desktop in Linux-container mode. Do not share `.venv` or `node_modules` between Windows and WSL. `.gitattributes` handles line endings; no global Git setting is required.
- Work at the repository root. Confirm `docker context show` is the intended **local** engine. Use no `COMPOSE_*` overrides or alternate Compose files. `docker ps -a`, `docker network ls` and `docker volume ls` should show no unrelated resources with the `nyc311-platform` prefix. Never reuse, stop or reset a conflicting service.
- Before first startup, check `ss -ltn 'sport = :15439'` (WSL) or `Get-NetTCPConnection -State Listen -LocalPort 15439 -ErrorAction SilentlyContinue` (PowerShell); under WSL with Docker Desktop check the Windows side too. An unexpected listener means **stop**: resolve the ownership issue rather than probing the database, changing ports or displacing its owner. The same rule applies to dev servers on 8000/5173.

## Private team build (single origin)

Serve the locked React build and the read-only API together at **`http://127.0.0.1:18731/`**. See [deployment and authenticated ngrok instructions](docs/deployment.md) for preflight, build, start/stop and verification. This is a loopback service, not a public deployment; do not tunnel the development or database ports.

## Start locally (WSL or PowerShell)

```sh
uv sync --locked
uv run --locked python scripts/init_env.py
npm --prefix frontend ci
docker compose config --quiet
docker compose up -d --wait --wait-timeout 120 db
docker compose ps
docker compose port db 5432
docker compose exec -T db psql -X -U nyc311_local -d nyc311 -c "SELECT current_database(), version(), postgis_full_version();"
```

The initializer fills the `.env.example` placeholder with a random local password, creates gitignored `.env` and never replaces it. On Windows, keep the file in a private checkout. Keep the approved publication at `127.0.0.1:15439` and preserve this checkout's existing `.env` and Alpine Compose override. Do not set conflicting shell overrides for `NYC311_DB_*`; do not use generic `POSTGRES_*`, `PGHOST` or `DATABASE_URL` to configure this project. Avoid printing expanded Compose config or environment. The password initializes a fresh volume only; changing `.env` does not rotate an existing database password.

Compose project `nyc311-platform` runs only `db`: [postgis/postgis:16-3.7](https://github.com/postgis/docker-postgis#readme) (PostgreSQL 16 / PostGIS 3.7, Debian, upstream linux/amd64 image; Compose pins the published manifest digest for repeatability. Review and update the pin for security patches). The image initializes PostGIS in `nyc311`. Dedicated volume `nyc311-platform_pgdata` persists `/var/lib/postgresql/data`; the `nyc311-platform_default` network is not shared. `nyc311_local` is an initialization role for **local development only**. Use restricted application roles before deployment.

| Caller | Database endpoint |
| --- | --- |
| Local Python | `127.0.0.1:15439/nyc311` (verified project port only) |
| Future services on this Compose network | `db:5432/nyc311` (never the published port) |

`backend.app.db.config.database_url()` constructs the SQLAlchemy/psycopg URL without opening a connection. Use `in_compose=True` only inside this project's network and explicitly inject `NYC311_DB_PASSWORD` into the calling service. No fallback to other databases. The local API's DB-backed reads require the verified project publication on **15439**. `/health` never needs DB credentials or a connection.

In **two terminals**, from the root:

```sh
uv run --locked --env-file .env uvicorn backend.app.main:app --host 127.0.0.1 --port 8000 --reload --no-access-log
```

```sh
npm --prefix frontend run dev
```

Open <http://127.0.0.1:5173>. Vite proxies `/health` to FastAPI at <http://127.0.0.1:8000/health>; expect `{"status":"ok"}`. This is process liveness, not database readiness. Stop the dev servers with Ctrl+C; `docker compose stop db` stops **only the project database**, retaining the volume. Restart with the same `up` command. If Docker is unavailable, liveness and the non-integration checks still work; DB-backed endpoints return 503.

For database readiness call `GET http://127.0.0.1:8000/api/v1/ready`. Use `/api/v1/dataset` for the **actual local** accepted count and freshness. The [API contract](docs/api-contract.md) covers bounded search, detail, lookups, analytics, empty results and the unavailable spatial capability. The CityQuery shell uses same-origin `/health` and `/api/v1` through Vite. See the [design system](docs/design-system.md) and [frontend architecture and filter coverage](docs/frontend-architecture.md).

## Install the NYC 311 schema (explicit)

After the ownership checks above, from this checkout with its existing healthy `db` and `.env`:

```sh
uv run --locked --env-file .env alembic upgrade head
uv run --locked --env-file .env alembic current
uv run --locked --env-file .env alembic check
```

Revision `0001_nyc311_snapshot` creates four application tables and seeds the one NYC feed, not any requests. Do not use a generic URL, `create_all`, or downgrade the application database. See the [migration and refresh handoff](docs/schema-handoff.md) for the disposable test database policy and the [ERD](docs/erd.md) for keys.

## Reproducing the data work

A clean checkout can install the schema, build both applications, run the offline tests and inspect the aggregate evidence **without any 311 records**. Migration creates an empty fact table. The repository does not contain a database backup, request pages or the private acquisition ledger; it cannot restore the exact historical edition by itself.

- **ETL:** the [bounded pilot instructions](etl/README.md) cover capture, landing, acceptance, data-quality checks and idempotent replay. The [scale runbook](docs/scale-execution.md) covers the ten-month campaign, budget and resume gates. These are not startup steps or authorization for another download. A new acquisition needs a new explicit budget and review; never recreate a lost ledger or bypass a digest check. Use WSL for the campaign and spatial builder: their host-capacity and locking checks are not native PowerShell workflows.
- **Spatial derived data:** on the matching verified edition only, follow the [builder and reconciliation instructions](docs/spatial-neighborhood-matching.md#ownership-version-and-refresh). They use checksum-pinned public boundaries to construct private assignments in PostGIS. Do not export the assignments. The shared service on `127.0.0.1:18731` stops at districts; the [separate review launcher](docs/deployment.md#isolated-neighborhood-review) on `127.0.0.1:18732` is loopback-only and must never be tunneled.
- **Interpretation:** the live source can change; December 2024 is partial and the January–October 2025 evidence describes one accepted edition, not all NYC complaints. [Layout measurements](docs/member3-performance-evaluation.md) reached 1M rows; the 3M layout trial stopped on resource pressure. [Application timings](docs/application-query-performance.md) used the installed database, not that stopped trial. Neither series is a latency guarantee.

## Validation

```sh
uv run --locked ruff check .
uv run --locked ruff format --check .
uv run --locked pytest
npm --prefix frontend test
npm --prefix frontend run build
```

Default pytest skips live DB tests. On Windows, run the full Python suite in WSL: the campaign tests import the POSIX file-lock implementation. With the verified project's `db` healthy, opt in to the read-only version check and the migration/constraint cycle. The latter **creates and drops only its own newly generated scratch database** in that cluster, not the `nyc311` database. It needs the project-local credentials and permission to create a database and enable PostGIS there:

```sh
# WSL / bash
NYC311_TEST_DB=1 uv run --locked --env-file .env pytest -m integration
curl --fail http://127.0.0.1:8000/health  # API must be running
```

```powershell
# Windows PowerShell (liveness only; run DB integration tests in WSL as above)
Invoke-RestMethod http://127.0.0.1:8000/health  # API must be running
```

CI runs locked Python tests, Ruff lint/format, the opt-in PostgreSQL/PostGIS check and a clean npm install + TypeScript/Vite build. CI uses an ephemeral runner-local password, not repository secrets.

## Team handoff

| Area | Owner and boundary |
| --- | --- |
| Schema/profile docs, `migrations/`, `backend/app/db/models.py`, schema/profile tests | Member 1: [source profiling and mapping, relational design, migration, constraints and index verification](docs/member1-database-foundation.md). Use Alembic for schema changes and the [schema handoff](docs/schema-handoff.md) for the ETL and benchmark contracts. |
| `etl/`, `data/sample/` | Member 2: profile a small permitted, sanitized sample; document fields, IDs, nulls, timestamps and coordinate quality. Never commit bulk data. |
| `benchmarks/` | Member 3: define query semantics and baselines before adding indexes. |
| `backend/app/{api,schemas,services}`, `frontend/`, `tests/` | Member 4: extend the vertical slice after agreeing on a read-only API contract. |

The [original integration review](docs/integration-review.md) predates the accepted campaign. For this edition see [ingestion and budget reconciliation](docs/scale-execution.md), [query diagnosis](docs/application-query-performance.md), [integration checks and reproduction](docs/final-integration-validation.md) and [engineering guardrails](AGENTS.md). The 3M temporary-layout experiment stopped on resource pressure; it is not required to use or validate the application.
