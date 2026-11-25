# 2025 local execution runbook

**Executed:** all ten months accepted, 3,018,653 verified 2025 facts; see [Member 2](member2-final-validation.md). [Member 3](member3-performance-evaluation.md) reports the measured 100k/1M comparisons and the 3M resource stop. The API validation below is against the full application, not a benchmark tier.

Run only from this checkout on `feature/m4-backend-api`, with the original private files, ledger, project volume and Alpine override. These commands do not recreate a lost campaign. The historical [preflight](scale-handoff.md) and pilot evidence are not scale measurements.

```sh
git status --short --branch
ss -ltn 'sport = :15439'
docker context show
docker ps --filter publish=15439 --format '{{.Names}} {{.Ports}}'
docker compose config --quiet
uv sync --locked
uv run --locked ruff check . && uv run --locked ruff format --check .
uv run --locked pytest
NYC311_TEST_DB=1 uv run --locked --env-file .env pytest
uv run --locked --env-file .env alembic current && uv run --locked --env-file .env alembic check
npm --prefix frontend ci && npm --prefix frontend test && npm --prefix frontend run build
umask 077
uv run --locked --env-file .env python -m etl.campaign --authorize '2025-01:2025-10/3500000'
uv run --locked --env-file .env python -m etl.campaign_summary
```

The same **campaign** command is the resume command; never recreate the ledger or change the page size to get past a failed page. Inspect the reason and remaining allowance first. For a transient network/502/503/504 stop only, `uv run --locked --env-file .env python -m etl.resume_campaign --authorize '2025-01:2025-10/3500000'` waits 60 seconds, checks fresh aggregate coverage, and invokes the same guarded writer. At most six supervised restarts, never twice at an unchanged manifest frontier. No automatic retry of a 403, rate limit, failed probe, budget, resource or DQ stop. The initial (pilot-only) capacity command is deliberately no longer applicable after first acquisition. No new source pages are needed to report or benchmark completed work. The live source is not a transactionally frozen snapshot. An identical count cannot detect equal-and-opposite edits or all payload changes.

- `Month` pins the reviewed plan bytes, fixes the directory, projection, creation-time bounds, expected count and 6,000-record page size. No offset or cross-month query. Before/after source counts **and distinct keys** must agree with the plan, the saved keyset chain must validate, and a final source query must find zero rows beyond the last key. A short page, changing count, invalid file or ambiguous keyset stops admission, not an instruction to raise a cap. A complete *capture* does not imply accepted facts.
- The single private FULL-sync SQLite ledger charges each requested limit before transport, including retries and lost responses. The campaign adds a query SHA-256, month and limit in the **same transaction**; every retained page must have a matching charge. Private manifests retain query anchors, first/last key, immutable observation time, byte/record count and page SHA-256. Parts and manifests are fsynced and atomically renamed. Verified prefixes are reused, not re-observed or dated by file mtime.
- A fixed campaign lock excludes the evaluation runner. The writer authenticates the original 5k pilot, then admits one exact, complete manifest at a time via a connection-local permit. Pilot commands still have the pilot guard. Guarded `target()` attests the project/cluster/role on each month. Raw transactions and accepted parts remain independently durable. The original mapper, source-scoped upsert and precedence rules are unchanged. DQ rechecks each manifest → raw row → decision → winning fact plus population integrity. Distinct captures/keys, prior count + inserts, unchanged pilot key presence and a streaming **ordered** population digest distinguish updates from net new facts. No authoritative delete.
- `.local/scale-2025/campaign-v1.json` is fsynced after source checks, manifest admission, DQ and final resource checks. Only `accepted_at` means complete. A partially accepted month can have durable DB parts before that checkpoint. `status-v1.json` records run status, not proof that a process is alive. A process death releases the OS lock. Resume attests the same ledger and pilot, verifies prior accepted manifests/parts and charges and the current prefix; it reuses committed parts. Loss of a ledger, inconsistent capture, critical DQ error or inadequate capacity is a stop, not a reason to clear state.
- Capacity: retain the conservative 43 GiB free-space screen, including 12 GiB headroom on physical backing, volume and repo filesystems; ≥4 GiB available RAM; 2 GiB files, 6 GiB raw/staging, 3 GiB normalized, 6 GiB WAL. Check before/after months and periodically at page boundaries. A swap decline versus the start of a month stops the writer. DB statement/lock limits 180 s/5 s (accept-page statements 30 s); 1 GiB per-process workfile limit. These are bounded checks, not continuous OS reservations or sampled peak guarantees.

## Evaluate a frozen, accepted population

```sh
# Sequential, not parallel. Results are unique files under the private campaign directory.
uv run --locked --env-file .env python -m benchmarks.scale --tier 100000
uv run --locked --env-file .env python -m benchmarks.scale --tier 1000000
# Actual 3M trial stopped; this command now refuses the retained stop receipt.
# Do not remove it or rebaseline swap to obtain a result.
uv run --locked --env-file .env python -m benchmarks.scale --tier 3000000
uv run --locked --env-file .env python -m benchmarks.scale --api
# Independent, fresh-session diagnostic for the failed boards case (not a replacement):
uv run --locked --env-file .env python -m benchmarks.board_check
```

Only operate on accepted complete months within the approved 2025 window. If the source is unavailable or the remaining budget cannot cover the following month, a fully reconciled accepted prefix can be evaluated **only** if no following manifest was admitted and the entire fact digest is still the last accepted digest. Never mix these results with a later, larger freeze. Mark unavailable tiers as such. December pilot records remain in the application, not the benchmark tier. Repeatable-read, pinned capture chain, versioned nested hash order; one temporary cohort/layout pair, five read trials, one matched fresh-load and upsert trial per index configuration at scale (not five independent write trials). Workfiles limited to 1 GiB/PG process for layouts (at most two workers per operation); explicit temp relations checked separately against 8 GiB; guard reads cannot reserve disk or measure every transient peak. `DCWP`, `NYPD` and no agency filter exercise the same q1 contract; verify actual selectivity in each cohort. q5 is local only. Never publish its precise parameters/predicates. API uses its existing read pool and five-second statement timeout; the independent SQL oracle uses a separate bounded session. Measured ASGI client latency excludes internet latency.

## Validation and evidence boundary

On `feature/m4-backend-api`, HEAD remains `f28b476` with the previous working tree preserved. Locked sync, Ruff lint/format and `git diff --check` passed. Default pytest: **78 passed, 14 DB opt-outs**; guarded integration: **92 passed**. Alembic current `0001_nyc311_snapshot (head)`; check found no upgrade operations. Clean frontend install, 12 tests and production build passed. No migration, public API timeout, frontend feature, Compose override, or public index change. No commit/push/merge. The historical pilot ingestion, performance and API JSON SHA-256s are unchanged. The post-stop resource receipt/latch and board diagnostic were added after the measured runs; their addition is not a new performance trial.

## Full-population API validation

[Primary run](evidence/scale-api-v1.json) · [separate board diagnostic](evidence/scale-boards-v1.json). **Primary status: failed on one timeout**, not an all-green run. Actual ASGI handlers/read pool, unchanged 5 s statement timeout. SQL oracle used the same accepted population fingerprint, not the measured HTTP response. Sixteen of 17 route/parameter cases completed; verified bodies and cursors, exact dictionaries including both category pages, and truncated flags. Each completed case has one discarded warmup + five measurements, with range in JSON. Public radius remains disabled.

| Route/case | Result | Median client ms |
|---|---|---:|
| ready / dataset | loaded / 3,022,059; bounds and clocks matched | 4.15 / 132.98 |
| agencies / categories (2 pages) | 15 agencies, 193 categories | 1.64 / 1.65, 1.69 |
| DOT search first / next / detail | 181,175 matches, 100 + 100 ordered rows, checked detail | 2.70 / 3.02 / 1.99 |
| agency × category | 198 groups, 3,018,653 matches | 201.40 |
| closure, ten months | 193 groups with independently checked exclusions and medians | 2,898.12 |
| citywide borough / monthly trend | 6 labels / 10 months, 3,018,653 matches | 151.70 / 205.38 |
| Bronx boards | **HTTP 503; DB query canceled**, attempt 5 after three measured successes | **5,008.57 failed call**, no five-trial median |
| Queens boards | 20 groups, 739,122 matches | 127.21 |
| popular / uncommon category trends | 485,723 / 1 matches | 130.50 / 117.72 |
| one-hour closure | 27 groups, 759 matches | 5.75 |

A targeted fresh-pool diagnostic compared **every** successful response to simple fact-only grouping SQL: citywide 6 groups, Bronx 17 (665,832 facts), Queens 20, all correct in that run. Bronx requests ranged from ~125 ms to **1,055 ms**; Queens ~839–1,224 ms. It did not reproduce the cancellation and does not erase it. Closure is the consistently slow broad aggregate; the board failure is intermittent. A cached-plan or cache-state change is a hypothesis, not established by a canceled request. Investigate session-specific plans and group aggregation before changing a query, adding an index or promising a latency SLA.

Review aggregate outputs before copying to `docs/evidence/`. Never copy manifests, individual returned rows, raw EXPLAIN conditions, private logs, or the ledger to Git. Rerunning timing commands gives new timings even on the same population. Historical pilot commands requiring the original 5k **population digest** should now refuse the expanded DB; keep the original JSONs, do not rebuild/reset the application to rerun them.
