# CityQuery AI

[中文使用指南](docs/research/guide.zh-CN.md) · [Architecture](docs/research/architecture.md) · [Data and permissions](docs/research/data.md) · [Evaluation](docs/research/evaluation.md) · [Original course project](https://github.com/WYJbjtu/nyc311-urban-services/tree/f15d73158f6913f96117943d42e1f007f7923b7c)

How much of a change in neighborhood complaints survives a change of denominator? Which commutes still work if you leave 15 minutes later? CityQuery AI brings New York City service requests, housing, weather, Census estimates and transportation into one bilingual research application. You can ask a question, inspect the calculations, change an assumption and check the result in a manual analysis view.

This branch is an independent research extension of the City University of Hong Kong database systems project. The original team built CityQuery around NYC 311 and PostgreSQL/PostGIS. The research version adds an investigating assistant, multiple local analytical stores and a transportation engine. It runs on a trusted local machine and requires human review.

**Start with the [source checks](#build-and-test-without-private-data).** You can build both frontend profiles and exercise the agent and route solver with synthetic examples. The full application requires separately authorized data and a server-side DeepSeek key. This repository does not supply a populated installation.

![English assistant home showing example investigations and the Fast setting](docs/research/images/assistant.png)

## Explore an investigation

1. **Ask** for a monthly chart of residential noise requests in Queens in 2025. Expand the evidence and check the category, creation dates and geographic scope.
2. **Change the calculation.** Ask for requests per calendar day. Compare the new denominator and the ordering of the months. A presentation-only follow-up can reuse the same evidence. Changing the period or adding a measure may require new reads.
3. **Verify manually.** In Quick Analysis choose a comparison or a trend. Use Detailed Search for supported record views and filters. Data Status shows coverage and gaps. Database Lab exposes query and quality evidence, including historical course benchmarks.
4. **Explore geography.** Switch among NYC 311, HPD housing, ACS census, rental market and weather. Navigate the city, the selected borough and a district or Census tabulation area with street detail. Finer map detail does not create finer statistics. Check geography labels and withheld values before comparing areas.

![Explore showing NYC 311 requests for November 2026 by borough](docs/research/images/explore.png)

The screenshots show a clean session on the research build. The map uses NYC 311 aggregates and NYC Department of City Planning boundaries. The assistant's example budget is hypothetical. No commercial observations or private conversations are shown.

### Trips and housing

Use Assistant, Quick Analysis or Detailed Search for transportation. The local routing engine combines service calendars, departure times, rides, transfers and pedestrian network costs. Compare multiple departure times from public anchors. Review walking, waiting and each ride separately. Historical ridership and reliability describe past service. On-demand feeds can report current conditions when available. Explore has no transit map.

Housing comparisons can apply household size, bedrooms, budget, commute constraints and neighborhood indicators. Commercial benchmarks and the resulting comparisons stay local. Public starting points cannot establish the journey from a particular home. Asking rents cannot establish availability or the price of a lease.

### How answers are produced

The React and TypeScript client uses relative paths to a FastAPI backend. DeepSeek can propose typed tool calls, ask for clarification, revise an approach after a failed read and resume an investigation. Python validates the proposal and executes bounded operations over read-only DuckDB, SQLite and geographic indexes. Deterministic code handles comparisons, arithmetic, spatial relationships and a C++ timetable scan. Evidence and scope checks inform answer composition and the choice of table, chart or journey card.

The four settings are **Fast** (default Flash), **Thinking** (Flash with high reasoning), **Deep Analysis** (V4 Pro with high reasoning) and **Adaptive** (experimental escalation). The launcher uses **OBSERVE** mode. Resource tracking is not a spending cap. One question or follow-up can trigger several paid calls. Temporary investigation state is held in memory and expires. Restarting loses that state.

See the [execution and storage architecture](docs/research/architecture.md) for the code paths. The [evaluation summary](docs/research/evaluation.md) separates browser checks and independent calculations from historical live-model comparisons. On one December 26 build, reviewers marked 27 of 29 repeated turns complete and 9 of 17 previously unseen turns complete. The sets differ, and later builds changed the execution loop. These small experiments do not predict current accuracy. Check dates, units, denominators, location matches, rankings and unfinished parts even when execution succeeds.

## Build and test without private data

Use Linux or WSL2 on x86-64 with Bash, Git, Python 3.12, uv, Node.js 24 and npm. Keep the checkout on a Linux filesystem with executable bits and symlinks intact. The native routing test and compiler use `g++` with C++20 support. Run commands from the repository root in a shell without provider keys or database overrides.

```bash
git clone --branch research/cityquery-ai --single-branch https://github.com/WYJbjtu/nyc311-urban-services.git cityquery-ai
cd cityquery-ai
./init-local
uv run --locked pytest -q tests/test_health.py tests/test_autonomous_calculations.py tests/test_transit_router.py
```

`./init-local` runs `uv sync --locked` and `npm --prefix frontend ci --no-audit --no-fund`. It recreates frontend dependencies. The small test selection uses an in-process health check, scripted model proposals and a temporary timetable. With the compiler installed it checks, among other things, a five-minute transfer journey against a fifteen-minute direct journey.

Run the wider regression suite and build the research UI with the following commands.

```bash
uv run --locked pytest
uv run --locked ruff check .
uv run --locked ruff format --check .
npm --prefix frontend test
CITYQUERY_RESEARCH=1 npm --prefix frontend run build
```

The unflagged `npm --prefix frontend run build` builds the course profile. Database integrations and edition-specific checks have separate prerequisites and may skip. No paid experiment is needed for the default tests. The historical utilities under `evaluation/ai` support regression tests, and some standalone entry points can invoke paid services.

## Run the full research application

### Prepare a compatible store

The inspected research installation contained 7,559,695 NYC 311 requests from January 2025 through December 22, 2026, with December incomplete. Other sources have separate periods, including ACS 2020–24 and 2025, HPD notices, weather observations, monthly rental indicators, HUD standards, 12 static transportation feeds and 12 historical transit sources. Check the [coverage table, acquisition dependencies and refresh commands](docs/research/data.md) before choosing dates.

On a new machine, follow the [private restore procedure](docs/research/data.md#starting-with-a-private-store) with a trusted, authorized backup. The launcher requires all accepted catalogue entries, including the commercial series, plus geographic, routing and historical assets. Initial reconstruction of 311 also needs the historical comparison snapshot. Without these inputs, use the source checks above. Startup does not acquire data. Every bulk 311 run needs an explicit acquisition budget.

### Configure the backend and start

The [environment template](.env.example) lists placeholders. The AI launcher reads the backend process environment directly. It does not load the course `.env`. Keep provider credentials out of Vite, shell history, Git and browser code. Use a private shell or your secret manager. Optional Bus Time queries require `CITYQUERY_MTA_BUS_TIME_KEY`. Set `CITYQUERY_AI_GEOSEARCH=0` to disable NYC GeoSearch.

```bash
bash scripts/research.sh db
bash scripts/research.sh data-status
unset CITYQUERY_AI_URL
read -rsp 'DeepSeek API key ' DEEPSEEK_API_KEY && echo
export DEEPSEEK_API_KEY
./start-local
./status-local
curl -fsS http://127.0.0.1:18733/health
curl -fsS http://127.0.0.1:18733/api/v1/ready
```

Open [CityQuery AI](http://127.0.0.1:18733/) and choose English or 中文. The launcher verifies dependencies, checks the data, builds the research frontend when needed and serves it on loopback. `/health` reports liveness independently of any database. Readiness verifies the database, schema and loaded dataset. Status also checks the UI and model configuration without contacting DeepSeek.

Questions, analysis context and selected public aggregates can go to the model. Public place names may go to NYC GeoSearch. Use public landmarks or stations. Never enter personal information, home addresses or commercial results. Live transportation and some flow queries can contact official providers.

### Operate and recover

| Task | Command and effect |
| --- | --- |
| Inspect | `./logs-local` or `./logs-local --errors` shows recent lifecycle events. |
| Restart or stop | `./restart-local` validates the replacement before stopping the managed process. `./stop-local` leaves the course database alone. |
| Develop | Run `./dev-local` in the configured backend shell. In a separate credential-free shell run `CITYQUERY_RESEARCH=1 npm --prefix frontend run dev`. Vite on port 5173 proxies the API on 8000. Stop each with Ctrl+C. |
| Back up | Stop the app and other writers. `./backup-local --files-only` backs up research assets. `./backup-local` also requires the verified running course PostgreSQL service and includes its logical dump. Keep the full backup tree private and retain its manifest digest separately. |
| Restore | `./restore-local "$digest" --target recovered1` verifies a new store without switching. With the app stopped and `CITYQUERY_DATA_DIR` unset, run `./data-local select recovered1`, then `./start-local` and `./status-local`. Keep the previous store for rollback. |

See [本机运行](docs/LOCAL_OPERATIONS.md) and [备份与恢复](docs/BACKUP_AND_RESTORE.md) for detailed procedures. The application has no public deployment or production reliability guarantee.

## Source and attribution

- [Backend](backend/app) contains the API, schemas, readers, analytical services and [agent](backend/app/ai). [Frontend](frontend/src) contains the bilingual React views and API contracts.
- [Scripts](scripts) manage acquisition, verification, lifecycle and backups. [Python tests](tests) and [frontend tests](frontend/tests) cover the implementation.
- The original [academic delivery and contributors](https://github.com/WYJbjtu/nyc311-urban-services/blob/f15d73158f6913f96117943d42e1f007f7923b7c/README.md#contributors) are preserved. The course [ETL](etl), [migrations](migrations), [benchmarks](benchmarks) and earlier reports in `docs/` describe the separate PostgreSQL/PostGIS system. Do not initialize that database to run the research branch.
- Respect the [provider terms and source credits](docs/research/data.md#attribution-and-distribution-boundaries) and [bundled notices](frontend/public/licenses). StreetEasy and Zillow Research · Data Provided by Zillow Group. Walking data © [OpenStreetMap contributors](https://www.openstreetmap.org/copyright). No repository-wide software license has been selected. That decision remains with the rights holders.
