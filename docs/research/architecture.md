# How CityQuery AI runs an investigation

The research application serves one trusted operator on loopback. React owns interaction and rendering. FastAPI owns credentials, analytical permissions, the investigation and the evidence presented to the user. A model can propose an operation. The server decides whether to execute it, which edition to read and which results may leave the machine.

```mermaid
flowchart TD
  UI["React + TypeScript · English / 中文"] --> API["FastAPI · /api/v1"]
  API -->|chat| Agent["Analyst · objectives and review"]
  API -->|interactive queries| Services["Analytical, map and transit services"]
  Agent <--> Memory["In-memory investigation branches"]
  Agent -->|public brief| Model["DeepSeek"]
  Model -->|JSON proposal| Agent
  Agent -->|validated actions| Tools["Workspace · evidence and dependencies"]
  Tools --> Services
  Services --> DB["DuckDB · SQLite · local files and indexes"]
  Services -->|on demand| Live["Transit feeds"]
  Tools -->|observations and gaps| Agent
  Agent -->|checked reply and visual specifications| UI
  Build["Offline builders and validation"] --> DB
```

## Entry points

[App.tsx](../../frontend/src/App.tsx) switches between the Assistant, Explore, Quick Analysis and Detailed Search, with Database Lab and Data Status available separately. The interactive pages can request the underlying measures without paying for model inference. The browser uses relative paths. The [research factory](../../scripts/ai_research.py) serves the built client and API together, or Vite proxies to a development API.

The [chat router](../../backend/app/api/ai.py) checks request shape and origin, limits concurrent runs and handles disconnects. The browser receives local progress events via NDJSON followed by one complete reply. Cancel can interrupt a running request or read, but a provider request may already have incurred a charge.

## One turn through the Assistant

1. **Recover the task.** [Analyst.run](../../backend/app/ai/analyst.py) checks the question, language and optional parent. [Investigation routing](../../backend/app/ai/investigations.py) considers the active and earlier subjects. A pending clarification can preserve the requested period, measure, public place candidates, travel constraints and chart preference. A reply can fill one missing slot, revise an earlier constraint or start a separate investigation. Ambiguous references may require another question.
2. **Discover and propose.** The [action directory](../../backend/app/ai/guide.py) and [typed contracts](../../backend/app/ai/decisions.py) describe the available operations, vocabulary and result handles. The [DeepSeek adapter](../../backend/app/ai/deepseek.py) sends the question and a selected public context over HTTPS. The model returns a JSON decision to search for places, read data, calculate, clarify or synthesize. The product uses the adapter's `decide` path. The earlier native tool-calling interface remains for historical experiments and tests.
3. **Execute locally.** The [workspace](../../backend/app/ai/workspace.py) validates proposed arguments and dependencies, assigns evidence IDs and can batch independent reads. A later operation can use a previously observed row. Semantic queries compile to controlled expressions with bound parameters. The model has no general SQL, shell or filesystem tool.
4. **Review and replan.** The [research loop](../../backend/app/ai/research_loop.py) records requested measures, evidence, missing work and reasons an action failed. The next decision sees observations and correction hints. It can narrow a scope, change a method or reuse compatible evidence. Repeated work without progress can lead to a partial result or failure.
5. **Compose and display.** [Grounding](../../backend/app/ai/grounding.py) resolves references such as `E1.total`. [Cross-source review](../../backend/app/ai/study_review.py) checks units, scope and claims. The server selects compatible tables, charts and maps. [Client checks](../../frontend/src/api/assistant.ts) and [React views](../../frontend/src/pages/Findings.tsx) interpret structured results. These checks can miss mistaken intent, a misleading recommendation or an incomplete comparison. Review the sources and calculations alongside the prose.

Fast defaults to Flash with thinking disabled. Thinking uses Flash with high reasoning, and Deep uses Pro with high reasoning. Adaptive can promote a turn based on methodology, progress and cross-source needs. The local launcher uses **OBSERVE**. Usage is recorded locally and does not impose a spending cap.

A server-side turn snapshot is bound to the browser session and conversation by an opaque parent handle. The process retains at most 128 entries for up to two hours. A restart loses this history. Local traces and usage ledgers serve diagnostics and accounting. They cannot restore a conversation.

## Calculations and disclosure

| Question | What the local code does |
| --- | --- |
| What changed between periods? | [311 queries](../../backend/app/ai/semantic.py) calculate counts, shares and closure distributions. [Paired decomposition](../../backend/app/ai/decomposition.py) aligns groups before ranking and separates count changes from changes in rank. |
| Are two measures associated? | Weather, housing and census operations align supported dates, areas and denominators. [Association code](../../backend/app/ai/associations.py) computes descriptive statistics. Reporting behavior and population differences can confound an apparent relationship. |
| Which place did the user mean? | Local landmark, street, boundary and stop indexes resolve public names. Explore navigates city, borough and local street views across 311, HPD, ACS, rental and weather layers. [Layer rules](../../frontend/src/analysis/atlasLayers.ts) preserve each statistic's native geography. A local zoom cannot turn a borough value into a district measurement. |
| Can a commute fit the stated constraints? | The [router](../../backend/app/services/transit_router.py) selects GTFS service dates and ranks journeys. A [C++ reverse timetable scan](../../backend/app/services/transit_scan.cpp) and [bounded Dijkstra search](../../backend/app/services/transit_walk.py) over the pedestrian network compute rides and walking links. Historical ridership and reliability are separate queries. On-demand live predictions and alerts do not reroute a scheduled trip. |
| How does a budget change the comparison? | [Area comparisons](../../backend/app/ai/area_comparison.py) and [local rent calculations](../../backend/app/ai/rentals.py) combine compatible scenarios with public context. Commercial values, derived rankings and [price-sensitive wording](../../backend/app/ai/rental_text.py) stay local. The question itself goes to the provider. Use public, non-sensitive questions and never paste private results into a follow-up. |

## Stores and lifecycle

- The course project uses its own PostgreSQL/PostGIS database. The [research reader](../../backend/app/db/reader.py) selects a separate read-only [DuckDB pool](../../backend/app/db/research.py) for 311. It checks the accepted edition and disables external access. A missing research store cannot silently fall back to the course database.
- Offline acquisition and refresh scripts build candidate editions and verify them before activation. The [edition resolver](../../backend/app/db/edition.py) pins accepted pointers for the serving process. SQLite holds reference data including HPD, ACS, weather and geographic indexes. Separate files hold rental series and HUD schedules. Transportation uses its own DuckDB snapshots, lookup indexes and memory-mapped routing arrays.
- [Local commands](../../scripts/local_ops.py) check dependency versions, data manifests, the frontend build and listener ownership. [Startup validation](../../scripts/local_check.py) checks counts, geographic assets and routing artifacts. `/health` only reports liveness. Check `/api/v1/ready`, Data Status and `./status-local` for availability.
- [Backup and recovery](../../scripts/local_backup.py) use private manifests and deduplicated objects. Restore verifies a separate target before the operator selects it. The optional course database dump has its own checks. The source repository alone cannot recreate the accepted data editions.
