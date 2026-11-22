# CityQuery performance evaluation

## Scope

This experiment compares PostgreSQL storage and retrieval for one accepted NYC
311 snapshot. Both layouts use the same request IDs, retained data and query
parameters. The baseline uses the installed time and spatial indexes. The
candidate adds an agency-leading index to each layout. A separate synthetic
integration test checks query correctness.

## Run record

| Item | Value |
|---|---|
| Data source | NYC Open Data, `erm2-nwe9` |
| Accepted snapshot digest, mapping version, dates and tier sizes | Pending approved snapshot |
| PostgreSQL, PostGIS, hardware and container limits | Pending measurement |
| Query parameters, cache state and repetitions | Record from comparison output |
| Real coordinate approval and coverage | Record if radius search is included |

## Results to record

| Tier | Query and actual selectivity | Layout | Baseline median and range (ms) | Candidate median and range (ms) | Scan and buffer changes |
|---|---|---|---|---|---|
| Pending | Department + time range | Normalized / flat | Pending | Pending | Pending |

| Tier | Layout and index configuration | Table + index bytes | Bytes per request | Owned sequence bytes | Load and upsert probe (ms) |
|---|---|---|---|---|---|
| Pending | Normalized / flat | Pending | Pending | Pending | Pending |

Record the tested population and index costs before recommending an index.
Use the scan type, estimates versus actual rows, and buffers to explain observed
changes. Include any broad queries for which a sequential scan performs well.
Time-to-close is the median reported wall-clock duration among eligible closed
requests. Present the denominator and exclusion counts. The accepted snapshot
cannot answer historical status or prove cross-city applicability.

## Member 3 presentation

1. Show the searchable request list and explain how its time and ID cursor
   handles tied timestamps.
2. Show the exact comparison setup: identical accepted rows, normalized versus
   flat storage, and the one candidate index.
3. Present one selective query's plan, median and range before and after the
   candidate index. Pair this with the storage and write costs.
4. State the scale and limitations of the measurement. Describe the closure
   denominator and the conditions for measuring real spatial data.
