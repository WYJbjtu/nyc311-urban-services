# CityQuery private team origin

**Local URL: `http://127.0.0.1:18731/`.** One process serves the production React build, `/health`, and `/api/v1/*`. `/#/explore`, `/#/quick-analysis`, `/#/detailed-search` and `/#/database-lab` work on direct navigation and refresh: the fragment is handled by React, not rewritten by the proxy. No Vite server, CORS proxy, database migration, new dataset or public hostname is needed to run this profile.

## Build and start (bash, WSL or PowerShell)

Run from the repository root with the existing non-versioned `.env`, Compose override, project volume and accepted DB. Use the same local Docker context and OS environment as the verified project; do not change configuration to work around a failed check. In WSL with a separate Windows listener/port proxy, also check the Windows host. Do not target Windows-native PostgreSQL.

```sh
git status --short --branch
docker context show
docker compose config --quiet
docker compose ps db
docker compose port db 5432
```

The project must be `nyc311-platform`, service `db`, volume `nyc311-platform_pgdata`, publication **only** `127.0.0.1:15439`, DB `nyc311`. Do not start, migrate, reset or switch databases as part of deployment. Inspect port **18731** with `ss -ltn 'sport = :18731'` on Linux/WSL, or `Get-NetTCPConnection -State Listen -LocalPort 18731 -ErrorAction SilentlyContinue` on Windows. Check `docker ps --filter publish=18731` too. On first start it must be free; if this profile is already running, use the local stop command before rebuilding. If ownership is unexpected, stop the setup, **not the other service**.

```sh
uv sync --locked
npm --prefix frontend ci
npm --prefix frontend run build
uv run --locked --env-file .env python -m scripts.cityquery start
```

The last command is the exact **foreground start command** for both platforms. The launcher binds and retains the IPv4 loopback socket; it refuses an occupied port and has no alternate host/port flag. One worker, no reload, no access log, no trusted forwarded headers. Inspect these URLs in a browser (or with `curl --fail` / PowerShell `Invoke-RestMethod`):

| Path | Expected |
|---|---|
| `/` | Built HTML referencing same-origin hashed JS and CSS |
| `/health` | `{"status":"ok"}` — process liveness only |
| `/api/v1/ready` | `reachable`, `available`, `loaded` for this installed DB |
| `/api/v1/dataset` | `accepted_count: 3022059`, `coverage.status: verified` for this edition |

**Graceful shutdown:** press Ctrl+C in the start terminal, or from another terminal in the *same checkout*:

```sh
uv run --locked python -m scripts.cityquery stop
```

Stop uses a private per-instance file under `.local/cityquery-server/` to signal the owning server and waits for acknowledgement. No HTTP shutdown endpoint, PID killing, port-owner killing, or Docker stop command. It does not stop the database or the development servers. After an unclean exit, inspect port ownership; a new start can supersede a stale control record **only after acquiring the listener**. For an update: close any tunnel, stop the app, rebuild, start again, repeat local checks. Assets are snapshotted at startup; don't edit a live build expecting hot reload. Original Vite development commands on 5173/8000 remain in the [README](https://github.com/WYJbjtu/nyc311-urban-services/blob/f15d73158f6913f96117943d42e1f007f7923b7c/README.md).

## Security boundary

- The deploy factory registers the **same** application routes, error handlers, and reader lifespan as development. Each physical DB connection still checks the local Compose owner, service, mount, publication and cluster/system identifier. No DB connections on module import. Read-only repeatable-read transactions, five-second per-statement budget, pool size 4 / zero overflow / two-second checkout timeout. Uvicorn caps concurrency at 32; overload/expensive queries may return 503. Do not increase limits to mask failures.
- The extra HTTP resources are exact **GET/HEAD** routes for `/` and `/index.html`, the hashed application JS/CSS, two fonts, the SHA-pinned public DCP boundary asset, and three licenses. No catch-all route and no disk path derived from an HTTP request. Missing, ambiguous or linked required assets fail startup; JS/CSS source maps are not supported. New public assets require review. Build only from a trusted checkout; never put secrets into Vite build variables. Compiled client JS and CSS are intentionally downloadable, not a secret store.
- Unknown routes return 404 (including unknown API routes, not a misleading `index.html`). No directory mounts for the repository, `.env`, `.git`, original source, `data`, `.local`, ETL or evidence files. The **Lab API's curated projection** of approved measurements and SQL *templates* remains available; there is no file browser or SQL execution endpoint. No complaint coordinates, addresses, raw narratives or public radius search are added.
- Production omits OpenAPI, Swagger UI and ReDoc and disables slash redirects. Only local upstream `Host` values are accepted. API responses are not cached. CSP permits self-hosted code/fonts, same-origin API calls and HTTPS OSM imagery; inline styles remain necessary for map layout. Framing, sniffing, camera, microphone and browser geolocation are disabled. HTTPS clients can use the normal share links, exports and street tiles. OSM sees the client's viewed tiles and origin, not complaint points; respect the [tile policy](map-data-sources.md).
- **Loopback is not user authentication.** Local processes/users on the host are trusted; do not publish or forward any listener at the OS/router/firewall. The application uses the existing project-local initialization role behind read-only sessions, not a new least-privilege deployment role. This is a limited private review setup, not clearance for an anonymous or multi-tenant public service.

## Isolated neighborhood review

The installed derived spatial edition is **local review only**. The normal `scripts.cityquery` shared origin never mounts the neighborhood router and retains district-level street badges. Do not replace/restart the shared origin or its tunnel to enable this review. Do not forward **18732**. A separate fixed **127.0.0.1:18732** listener serves the built bundle with the original static allowlist, trusted hosts, CSP and read pool, plus the local review router. Neither application creates database objects or loads boundaries on startup.

Inspect Compose ownership/port as above; check `ss -ltnp 'sport = :18732'`, `docker ps --filter publish=18732` and the Windows listener if applicable. For a first start the port must be free. Stop setup if ownership is unexpected. Build from the repo root (`uv sync --locked`, `npm --prefix frontend ci`, `npm --prefix frontend run build`). If the edition is absent, use the **offline** [setup and verification procedure](spatial-neighborhood-matching.md); do not attempt setup as an HTTP request.

```sh
uv run --locked --env-file .env python -m scripts.neighborhood_review
```

Foreground, one local review process; Ctrl+C stops **only that process**. Open `http://127.0.0.1:18732/`. Check `/api/v1/spatial-mode` → `{"local_review":true}`, `/ready` under `/api/v1`, and `/api/v1/dataset`. Choose All problems, Brooklyn → District 2. Open a neighborhood card, select **Custom dates**, enter October 10 through October 16, 2025, then **Apply filters**. The existing map and selected area stay in place; markers, card, coverage, regional statistics and trend read the applied days. Try a single day (a valid but potentially suppressed cell), Dec 31–Jan 10 (partial) or a date beyond the edition (unavailable). The trusted district workspace can inspect out-of-coverage intervals without manufacturing zeros or changing the shared selector. Quick Analysis retains the interval and NTA; Detailed Search keeps the interval and reported district, never the NTA. Changing dates on this installed edition needs only a code/build update, **not a new spatial build**. Without local review (`local_review:false`) the same front-end build uses the approved reported-district badges; `/api/v1/neighborhood/areas` is 404 even if the schema exists. Do not use the shared launcher's `stop` command to manage review. Neither a private URL nor OAuth on a tunnel approves small-area disclosure. Reproduce production-build Chromium checks with `node frontend/scripts/inspect-neighborhood.mjs` (set `CITYQUERY_BROWSER_PATH` if necessary). The four viewport checks cover an already-open card, preserved zoom/pan, a delayed obsolete response, suppressed and unavailable results, partial coverage, hash back/forward and both navigation targets. The desktop run also exercises query failure/retry. Private captures stay under `.local/neighborhood/screens/`. See [matching and SQL parity](spatial-neighborhood-matching.md#correctness-checks) and [timings](application-query-performance.md#exact-custom-date-reads-installed-3022059-fact-edition).

## Authenticated ngrok endpoint (approved operators only)

**No tunnel is required for local validation.** If the private shared endpoint is already running, leave it and its policy unchanged. The following is a setup example, not a description of live credentials or a step in repository delivery. A tunnel creates Internet reachability even without a firewall change. Obtain team approval, an approved ngrok account/agent and HTTPS domain, and the exact identity allowlist first. Keep agent credentials in its private per-user configuration/secret store, not `.env`, the frontend, Git, command examples, or screenshots. Run the agent on the same loopback host/network namespace as CityQuery. Do not use `ngrok tcp` or forward ports 15439, 5432, 8000, 5173, or an inspection UI.

Example for a current ngrok v3 agent with Google OAuth enabled. Save this as Git-ignored `.local/cityquery-ngrok.yml`. Replace the non-routable example identity with the **specific approved team account(s)**. Sign-in alone, or knowing the URL, is not team authorization. Apply the policy to **all paths** at endpoint creation, not after opening an unprotected endpoint.

```yaml
on_http_request:
  - actions:
      - type: oauth
        config:
          provider: google
  - expressions:
      - "!has(actions.ngrok.oauth.identity.email) || !(actions.ngrok.oauth.identity.email in ['approved.member@example.invalid'])"
    actions:
      - type: deny
        config:
          status_code: 403
  - actions:
      - type: add-headers
        config:
          headers:
            host: '127.0.0.1:18731'
```

The last action rewrites only the upstream Host; the browser still sees the HTTPS ngrok origin. TLS terminates at ngrok; the last hop is local HTTP. When authorized, substitute your account's **actual assigned HTTPS URL** for the `.invalid` example and run in a separate foreground terminal:

```sh
ngrok http http://127.0.0.1:18731 --url https://your-assigned-domain.example.invalid --traffic-policy-file .local/cityquery-ngrok.yml --inspect=false
```

Before sharing, use a fresh browser session to check that `/`, an asset URL, and `/api/v1/dataset` **all require sign-in**; check an authenticated non-member receives 403 and a listed member can load all four workflows. If policy validation, login, allowlisting, host rewriting, or HTTPS fails, **close the tunnel; do not retry without the policy**. Do not enable request-body capture; review the account's cloud traffic/metadata retention separately from local `--inspect=false`. Stop the ngrok process with Ctrl+C, verify the remote endpoint is offline, then stop CityQuery if required. The local build checks recorded below did not install an ngrok binary or test a real OAuth login.

Official references: [agent CLI](https://ngrok.com/docs/gateway/agent/cli), [OAuth Traffic Policy](https://ngrok.com/docs/gateway/traffic-policy/examples/oauth-protection), [HTTP endpoints and Host handling](https://ngrok.com/docs/gateway/endpoints/http).

## Verification record and reproduction

- Locked build: strict TypeScript and Vite succeeded. Verified initial bind availability, then the running listener on **127.0.0.1 only**; a second start refused. Tested managed stop, observed the port released, restarted and confirmed DB readiness. No app DB DDL or writes; no database was copied or reloaded.
- `uv run --locked pytest` covers the production resource allowlist, rejected builds/links, Host restriction, disabled documentation, 404/405 behavior, API/liveness independence and existing offline regressions. Result: **85 passed, 15 DB opt-outs**. No migration/fixture suite was run against the installed edition. `npm --prefix frontend test`: **21 passed**. Ruff lint/format and `git diff --check` passed.
- `node frontend/scripts/inspect.mjs --production` uses the **built** single origin (not Vite) and the real accepted data. Chromium exercised Explore city/district drill-down and tiles, filtered Quick Analysis including chart/table/CSV, keyset Detailed Search + detail dialog, and Database Lab index/case/plan selection. Thirteen private captures under `.local/deployment/screens/`, zero uncaught page errors or horizontal overflow in tested frames. It separately injects browser-only failure responses to check retry UI.
- `node frontend/scripts/check-production-https.mjs` creates a **temporary loopback-only** TLS terminator, forwards to 18731, and pins only the temporary self-signed certificate's public key in a test browser. Requires local OpenSSL. The key is removed on completion; no system trust store change. Observed secure context, verified population **3,022,059**, same-origin HTTPS JS/CSS/fonts/GeoJSON/API and successful external **HTTPS** OSM tiles with no CSP violations. Fifteen private, debug or unregistered paths returned 404 through this ingress, including `/.env`, `/.local/scale-2025/acquisition.sqlite3`, `/docs/evidence/scale-ingestion-v1.json`, `/data/` and original client/server source paths. This is not a claim that ngrok OAuth or a public deployment has been tested.

For either browser command, set `CITYQUERY_BROWSER_PATH` to an existing compatible Chromium executable if it isn't in Playwright's expected location (bash: `export CITYQUERY_BROWSER_PATH=/absolute/path/to/chrome`; PowerShell: `$env:CITYQUERY_BROWSER_PATH='C:\path\to\chrome.exe'`). No global install is part of startup. The launcher is platform-neutral Python; the observed host/browser tests were on Linux, not a Windows-native deployment trial.
