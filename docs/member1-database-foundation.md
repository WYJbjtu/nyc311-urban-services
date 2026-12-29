# Member 1 — Database foundation

Member 1 designed and delivered the relational foundation for the NYC 311 snapshot: source profiling and field mapping, the normalized schema and ER diagram, SQLAlchemy models, the Alembic migration, integrity and spatial indexes, and database verification. The schema work was integrated in [PR #1](https://github.com/WYJbjtu/nyc311-urban-services/pull/1). This guide points to the design and implementation evidence; the later ingestion campaign, performance results and application have their own evidence.

## What was delivered

| Deliverable | What to look for | Evidence |
|---|---|---|
| Source profiling and field mapping | Ten bounded windows returned 5,000 records for design profiling. The 5,000 nonblank source keys were distinct **in that sample**. The field inventory maps publisher names, types, nullability and retention decisions; the checked-in summary contains aggregates, not loadable records. | [Profile](data-profiling.md#observed-structure-missingness-and-quality) · [Field inventory](source-field-mapping.md) · [Aggregate evidence](profile-summary.json) · [Profiling script](../scripts/profile_nyc311.py) |
| Logical design and ERD | Four relations: `data_sources`, `agencies`, `categories`, and `service_requests`. The fact grain is one latest accepted observation per request, not a status history. A stable internal `request_id` and `UNIQUE(source_id, external_request_id)` support references and refreshes without losing the publisher's text key. | [ERD and cardinalities](erd.md) · [Relations and determinants](schema-design.md#implemented-relations-and-determinants) · [Decision record](schema-review.md#decisions-and-remaining-conditions) |
| ORM, migration and integrity | The four SQLAlchemy models mirror Alembic revision `0001_nyc311_snapshot`. A composite foreign key prevents attaching a request to an agency code from another source. Optional agency/category values can stay null; the migration seeds the feed registry, not request data. | [Models](../backend/app/db/models.py) · [Alembic revision](../migrations/versions/0001_nyc311_snapshot.py) · [Installed objects and verification](schema-handoff.md#run-and-verify) |
| Physical design and query handoff | The `(created_at DESC, request_id DESC)` B-tree supports newest-first, tie-safe pagination. The partial GiST index covers non-null `geography(Point,4326)` for local, metre-based spatial queries. Additional candidate indexes belong to benchmarks, not this migration. | [Installed indexes](schema-design.md#installed-indexes-and-physical-choices) · [Six query contracts](schema-design.md#application-query-contracts-for-member-3) · [Benchmark protocol](schema-handoff.md#benchmark-protocol-for-member-3) |
| Database verification | Offline checks cover profile rules and generated migration SQL. The DB-enabled migration cycle uses a disposable database to check upgrade/re-upgrade, ORM schema drift, key and foreign-key constraints, stable identity on refresh, spatial types, metre distances and index eligibility. | [Profile tests](../tests/test_profile_nyc311.py) · [Offline schema tests](../tests/test_schema.py) · [DB integration tests](../tests/test_schema_database.py) |

## Design decisions and boundaries

- **Identity and normalization.** Agency identity is `(source_id, agency_code)`; the observation's reported agency name is not the agency dictionary's optional reviewed display name. Category identity is the exact first-level label in this single-feed deployment, not ownership by one agency. Keeping the reviewed display name and category label in their dictionaries removes those transitive dependencies from the fact table under the [stated 3NF assumptions](schema-design.md#normalization-alternatives-and-scope). This does not establish a multi-city taxonomy.
- **Time and location semantics.** Preserve publisher business timestamps as wall times and keep observation and ingestion instants separate. A missing or reversed close time remains detectable; only currently closed records with valid, nonnegative differences qualify for the recorded closure-duration median. Reported borough and board are not derived from the optional point. The GiST index does not imply a public proximity endpoint or any disclosure of precise request locations.
- **Evidence and attribution.** The 5,000-row profiling study is separate from the later 5,000-row ETL pilot, even though the counts match. See the [Member 2 ingestion validation](member2-final-validation.md), the [Member 3 layout experiments](member3-performance-evaluation.md), and the [Member 4 application report](member4-final-report.md) for results beyond this foundation. The spatial fixture proves eligibility and distance semantics, not a real-data latency improvement.

## Reviewer checks

With the [locked project environment](https://github.com/WYJbjtu/nyc311-urban-services/blob/f15d73158f6913f96117943d42e1f007f7923b7c/README.md#prerequisites-and-isolation), the following checks need neither a running database nor a fresh data acquisition:

```sh
uv run --locked alembic upgrade head --sql
uv run --locked pytest tests/test_profile_nyc311.py tests/test_schema.py
```

For DB-enabled migration verification, follow the [schema handoff](schema-handoff.md#run-and-verify) and the [README validation steps](https://github.com/WYJbjtu/nyc311-urban-services/blob/f15d73158f6913f96117943d42e1f007f7923b7c/README.md#validation). The integration fixture creates and drops only its own new scratch database. Do not downgrade the project's `nyc311` database. No historical 311 rows are required for these schema checks.
