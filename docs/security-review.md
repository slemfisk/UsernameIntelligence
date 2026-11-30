# Security review package

This package is prepared for an **independent external assessment**, which **has not taken place
yet**. Readers: the external assessor.

It describes what exists and how it was tested, kept separate by kind of evidence:

- **Automated testing:** the test suites, benchmarks, scanners and container integration test
  referenced below.
- **Internal review:** the developer's threat model (`docs/threat-model.md`) and transport review
  (`docs/operations.md`).
- **Independent external assessment:** none so far.

The current findings and their severities are in `docs/release-readiness.md`. The reviewer
scope, rules of engagement and findings process are in
`docs/phase-10/external-security-assessment.md`.

Package version: Phase 10 (2026-11-30). It describes the release candidate commit named in
`docs/release-readiness.md`.

## Architecture

```
                 internet
                    | 443 (80 redirects)
          +---------v----------+   edge network
          |  Caddy (TLS, HSTS, |   - only published ports
          |  64 KB body limit) |   - replaces client X-Forwarded-*
          +---------+----------+
                    | http, X-Forwarded-For = peer
          +---------v----------+   edge + internal networks
          | Dashboard (Next.js |   - operator login, server-side sessions, CSRF
          | BFF, 1 process)    |   - nonce CSP, Host validation
          +---------+----------+   - fixed upstream paths, bearer token
                    | http, Authorization: Bearer, X-Request-ID
          +---------v----------+   internal (no internet) + egress networks
          | API (FastAPI,      |   - API keys, owner scoping, rate limits
          | 1 uvicorn worker)  |   - pinned DNS + global-address policy
          +----+----------+----+
               |          | https only, allowlisted hosts, port 443
        SQLite (WAL)   sites in the dataset
        /data volume
```

The supported topology is one host, one instance of each service, and one API process per
database file. See `docs/operations.md` § topology.

## Trust boundaries

| # | Boundary | Untrusted side | Controls at the boundary |
|---|---|---|---|
| TB1 | Internet → Caddy | any client | TLS, HSTS, 64 KB request bodies, client `X-Forwarded-*` replaced |
| TB2 | Caddy → dashboard | browser input (forwarded) | Host validation (421), session cookie, Origin / Sec-Fetch-Site / CSRF token on POST, login limiter, schema-validated bodies, nonce CSP on pages |
| TB3 | Dashboard → API | nothing user-chosen crosses it: fixed paths, validated IDs, allowlisted query keys | bearer token (server-side only), owner scoping, rate limits, request size caps |
| TB4 | API → internet | the dataset decides the hosts; the username fills a template | URL policy (https, 443, allowlisted host), DNS pinning to global addresses, redirect re-validation, body caps, deadlines |
| TB5 | Site responses → detection | arbitrary bytes from any listed site | 2 MiB cap, JSON integrity stage (Phase 10), depth limit, HTML/title caps, escaped literal matching, no stored bodies |
| TB6 | `sites.json` → engine | the dataset author | JSON Schema + model validation, size and nesting caps, safe regex subset, checksum pinning, audit |
| TB7 | Host / Docker daemon → containers | anyone with daemon access | none inside the app: daemon access is root-equivalent (DEP-1); see "Docker and secrets" |

## Authorization model

- **Dashboard:** one operator role. A valid session may do everything the dashboard offers;
  there are no per-user permissions (APP-2).
- **API principals:** every API key is a principal. Jobs, results, exports and event streams are
  scoped to the owning principal; another principal's job IDs answer 404, the same as an unknown
  ID. `GET /api/v1/status` additionally needs the principal to be listed in
  `USERNAME_INTEL_OPERATOR_PRINCIPALS`.
- **Dataset and readiness metadata** (`/sites`, `/categories`, `/datasets/readiness`) are visible
  to every principal; they contain no usernames that were searched (readiness reports only counts
  of test accounts).

## Rate limiting and resource limits

| Where | Limit (default) |
|---|---|
| Dashboard login | 5 attempts per client and 100 in total per 15 minutes; at most 100 live sessions |
| Dashboard sessions | 8 h absolute, 60 min idle (`UI_SESSION_HOURS`, `UI_SESSION_IDLE_MINUTES`) |
| API, per principal | 120 requests/min, burst 30; 2 active jobs (8 global); 5 usernames and concurrency 8 per job |
| API, failed authentication | 10/min, burst 5, per client address |
| API, public health endpoints | 60/min, burst 20, per client address |
| API request bodies / pages / exports | 16 KiB / 200 rows / 5 MiB |
| SSE | 4 streams per principal, 300 s each, 15 s heartbeat |
| Outbound | per-host concurrency and gaps from the dataset, global scheduler, 2 MiB bodies, attempt deadlines |

Limiter state is in memory: a restart resets it (APP-4).

## Authentication and sessions

**Operator to dashboard:**
- **Login:** a scrypt password (cost configurable), compared in constant time. Login is limited
  to 5 attempts per client and 100 in total per 15 minutes; the client address is
  `X-Forwarded-For` from the trusted proxy only.
- **Session:** an HMAC-signed `__Host-ui_session` cookie (HttpOnly, Secure, SameSite=Strict),
  verified in constant time.
- **Server-side registry:** absolute and idle expiry, logout, "sign out everywhere", and a fresh
  ID at every login. Every session ends on restart.

**State-changing requests:** same-origin `Origin` (`UI_PUBLIC_ORIGIN`), `Sec-Fetch-Site`, and a
per-session CSRF token.

**Dashboard to API:**
- **Credential:** one bearer token, server-side only and never in a client bundle (scanned at
  build).
- **API side:** keeps only SHA-256 digests of keys and compares them to every key in constant
  time. Startup fails without a valid key. Each key is a principal that owns its jobs.

**Identity model:** the API sees one principal for the whole dashboard. This is not per-user
identity (release-readiness APP-2).

## Endpoint inventory

**API.** Reachable only from the dashboard on the internal network; no published port.

| Method and path | Access | Notes |
|---|---|---|
| GET `/health` | public, rate-limited | ok / shutting_down |
| GET `/health/ready` | public, rate-limited | ready / not_ready, no details |
| GET `/api/v1/status` | operator principals only | global numbers, no usernames |
| GET `/api/v1/sites`, `/api/v1/categories` | bearer | dataset metadata |
| GET `/api/v1/datasets/readiness` | bearer | per-site readiness (Phase 10); 503 if the file on disk is not the loaded dataset |
| GET, POST `/api/v1/jobs` | bearer | owner-scoped list / create (16 KiB body, limits) |
| GET `/api/v1/jobs/{id}` | owner | same 404 for unknown, malformed or other owner's |
| POST `/api/v1/jobs/{id}/cancel` | owner | idempotent |
| GET `/api/v1/jobs/{id}/results` | owner | allowlisted filters, page caps |
| GET `/api/v1/jobs/{id}/export` | owner | json/csv, 5 MiB cap |
| GET `/api/v1/jobs/{id}/events` | owner | SSE, 4 per owner, 300 s, Last-Event-ID |

**Dashboard BFF** (`/api/*`). Session required unless marked public; every POST also needs the
same-origin check and a CSRF token (login: same-origin only):

| Method and path | Access |
|---|---|
| POST `/api/auth/login` | public, same-origin, rate-limited, 4 KiB JSON |
| POST `/api/auth/logout`, `/api/auth/logout-all` | session + CSRF |
| GET `/api/live`, `/api/ready` | public, ok / ready only |
| GET `/api/health`, `/api/sites`, `/api/categories` | session |
| GET, POST `/api/jobs` | session (+ CSRF for POST, 16 KiB JSON) |
| GET `/api/jobs/[id]`, `.../results`, `.../export`, `.../events` | session; IDs validated before any upstream call |
| POST `/api/jobs/[id]/cancel` | session + CSRF |

**Pages:** `/login` is public; everything else needs a session. The Dataset page
(`/dataset`, Phase 10) is a server component: it calls the API from the server, so it adds no
BFF route. All pages get the per-request
nonce CSP, and Host is validated (421 otherwise).

## URL, DNS and SSRF protections

- **Request URLs:** https only, port 443, the host must be in the allowlist built from the dataset
  and in the site's own host scope. No IP literals, no credentials, no SNI override, environment
  proxies ignored.
- **DNS:**
  - every answer must be a globally routable address (all of them, not just the first);
  - IPv4 embedded in IPv6 (mapped, NAT64, 6to4, Teredo) is unwrapped;
  - deprecated site-local `fec0::/10` is refused (Phase 7 fix);
  - the socket connects to the validated IP, so DNS rebinding can't swap it.
- **Redirects:** each hop is re-validated, with at most 5 hops and loop detection; cookies and
  authorization are dropped across hosts. A redirect that is not followed never counts as
  evidence of absence.
- **Responses:** 2 MiB body cap, a total deadline per attempt, and decoded-size accounting.
- **The dashboard as a proxy:** fixed upstream paths only, validated job IDs, allowlisted query
  parameters and headers, redirects refused, response size caps. Nothing in a browser request
  chooses a destination.
- **Tests:** `tests/test_url_policy.py`, `tests/test_transport.py`,
  `web/tests/bff/routes.test.ts`, `web/tests/bff/hardening.test.ts`.

## Dataset parsing protections

- **Size and structure:** files up to 32 MiB; duplicate JSON keys refused; absurd nesting refused;
  JSON Schema plus model validation; checksum pinning (`USERNAME_INTEL_DATASET_SHA256`).
- **`charset` regexes:** a backtracking-bounded subset (no groups, alternation, backreferences
  or lookarounds; at most 3 variable quantifiers; 200 characters), with matched input capped at
  256 characters. Pathological patterns are rejected at load, and the worst allowed patterns are
  timed in tests.
- **Phrases:** soft-404 phrases from the dataset are matched as escaped literals.
- **Responses (TB5):**
  - a body that declares or looks like JSON must be one complete, valid document, or the result
    is `unknown` (`response_truncated` / `response_invalid`; Phase 10, DET-3);
  - JSON nested beyond 64 levels is not parsed, and title/heading text is capped;
  - response bodies are never stored, only signals and redacted evidence (no query strings).
- **Audit:** `username-intel dataset audit` reports errors, security exclusions, warnings and
  info, read-only.
- **Tests:** `tests/test_regex_safety.py`, `tests/test_dataset.py`,
  `tests/test_detection_phase8.py`, `tests/test_quality.py`.

## Storage and backup design

- **SQLite:**
  - files 0600 in a 0700 directory, with `umask 077`;
  - WAL mode, with one writer and one read-only reader;
  - a quick check at start and `db check` on demand;
  - schema migrations take a verified backup first;
  - retention and size limits; disk full means 507 and a clean rollback.
- **Backups:** `db backup` uses the online backup API, so committed WAL pages are included. The
  copy is verified, then encrypted with age and streamed out of the container (`deploy/backup.sh`).
- **Restores:** `deploy/restore.sh` verifies before replacing anything, and can rehearse into a
  separate location.
- **Tests:** `tests/test_backup.py`, `deploy/tests/integration.sh`.

## Docker and secrets

- **Containers:**
  - every service is `read_only`, `cap_drop: [ALL]` and `no-new-privileges`, with a PID limit,
    memory limit and log rotation;
  - Caddy alone adds `NET_BIND_SERVICE`;
  - the images run as non-root users;
  - writable paths are tmpfs, plus the API's `/data` volume and Caddy's data/config volumes;
  - no host networking, no privileged containers, no Docker socket mount.
- **Networks:**
  - `internal` (dashboard ↔ API) has no route out;
  - `edge` (Caddy ↔ dashboard);
  - `egress` (API → internet).
  - Only Caddy publishes ports (80, 443); the integration test checks that the API and the
    dashboard have none.
- **Egress:** network-level egress is not restricted (Docker can't filter ports or destinations
  by itself). The application URL policy is the control: https/443, allowlisted hosts and
  global addresses only. A host firewall rule (`DOCKER-USER` chain) is the recommended second
  layer (finding DEP-5).
- **Secrets:**
  - the API keys, the dashboard password hash, the session secret and the API token reach the
    containers as environment variables from git-ignored `deploy/*.env` files (0600);
  - none is a build argument or part of an image;
  - the dashboard bundle is scanned for sentinel secrets at build;
  - gitleaks scans the history and the working tree in CI.
  - Anyone with Docker daemon access can read them (`docker inspect`), see DEP-1.
- **Supply chain:** base images are pinned by digest and actions by commit SHA. Both are checked
  by `deploy/tests/check-pins.sh` in CI, with lockfiles enforced.

## Logging

- **Format:** structured JSON lines with request IDs correlated across the dashboard and the API.
- **Never logged:** tokens, passwords, cookies, session IDs, raw headers, bodies, or searched
  usernames. Query strings are stripped (uvicorn's access log is disabled, aiosqlite and httpx
  are held at WARNING, Caddy deletes them).
- **Abuse resistance:** control characters are escaped; attacker-triggerable events are
  throttled.

## Known limitations

See `docs/release-readiness.md` (all findings) and the "Remaining weakness" entries of the 19
threats in `docs/threat-model.md`. The most relevant for an assessor:
- a single shared operator credential;
- secrets visible to Docker-daemon users;
- `style-src 'unsafe-inline'`;
- in-memory limiters;
- the dataset decides which public hosts are contacted;
- no live evaluation of detection.

## Reproducing the environment

All commands run from the repository root, against local infrastructure only:

```sh
uv sync --frozen && uv run pytest -q          # Python: API, engine, storage, security tests
uv run username-intel quality benchmark --corpus original   # synthetic, no network
uv run username-intel quality benchmark --corpus holdout
uv run username-intel dataset audit --dataset data/sites.json
uv run username-intel dataset readiness --dataset data/sites.json
(cd web && npm ci && npm test && npm run typecheck && npm run lint && npm run check:secrets)
sh deploy/tests/check-pins.sh                 # pinned images and actions
bash deploy/tests/integration.sh              # full stack in Docker: Caddy, dashboard, API
```

`tests/dev_stack.py` starts an API on local mock sites, so the dashboard can be exercised
without contacting any real site. An assessor who wants to test SSRF against the real transport
should use their own controlled DNS and hosts, never third-party sites.

## Test evidence index

| Area | Tests |
|---|---|
| Authentication, sessions, CSRF, Host and proxy trust | `web/tests/bff/routes.test.ts`, `web/tests/bff/hardening.test.ts`, `web/tests/unit/security.test.ts` |
| API authentication, owner scoping, limits, error envelope | `tests/test_api.py`, `tests/test_api_units.py`, `tests/test_api_ops.py`, `tests/test_api_persistence.py`, `tests/test_api_live.py` |
| URL policy, DNS rebinding, redirects, transport caps | `tests/test_url_policy.py`, `tests/test_transport.py` |
| Response processing and detection | `tests/test_detection.py`, `tests/test_detection_phase8.py`, `tests/test_detection_phase10.py` |
| Dataset parsing and regex safety | `tests/test_dataset.py`, `tests/test_regex_safety.py`, `tests/test_quality.py` |
| Storage, migrations, backup, corruption handling | `tests/test_storage.py`, `tests/test_backup.py` |
| SSE relay and graceful shutdown | `web/tests/bff/sse-relay.test.ts`, `deploy/tests/integration.sh` |
| Logging (no secrets or usernames) | log-capture assertions in `tests/test_api.py`, `tests/test_api_ops.py` and `tests/test_api_persistence.py`; `web/tests/bff/hardening.test.ts` |
| Supply chain and secrets | `deploy/tests/check-pins.sh`, gitleaks job in `.github/workflows/ci.yml`, `web/scripts/check-bundle-secrets.mjs` |

## Suggested scope for the external assessment

1. Authentication, session and CSRF handling in the BFF (`web/src/lib/server/*`,
   `web/src/proxy.ts`).
2. SSRF and DNS rebinding in `engine/url_policy.py` and `engine/transport.py` (including the
   httpx private-pool integration).
3. The BFF as a proxy: can any input choose an upstream destination, header or method?
4. Container and host deployment (`deploy/`), including Docker daemon exposure.
5. Dataset-driven inputs: malicious `sites.json` entries.
