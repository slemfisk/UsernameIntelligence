# Operations

How to deploy, run, monitor and recover the platform. The supported topology is exactly the one
described here. Readers: the operator. Threats and their mitigations are in
`docs/threat-model.md`.

## Supported topology

```
internet ──443/80──▶ Caddy (TLS, HSTS, body limit)      network: edge
                       │ reverse_proxy, flush_interval -1 (SSE)
                       ▼
                     dashboard (Next.js standalone, 1 process)   networks: edge + internal
                       │ fixed paths, bearer token, X-Request-ID
                       ▼
                     API (uvicorn, --workers 1)          networks: internal + egress
                       │                                 volume: api-data (/data)
                       ▼
                     SQLite (WAL) + the sites in the dataset (egress)
```

- **One host and one instance of each service.** Never scale `api`: one uvicorn worker per
  database file is a hard requirement (job control, rate limits and SSE counters are per
  process). The dashboard is also single-instance, because its session registry and login
  limiter live in memory.
- **Published ports:** Caddy's only. The API and the dashboard have none. The `internal` network
  has no internet route, so only the API reaches the outside world (via `egress`).
- **Containers:**
  - run as non-root (`app` uid 10001, `node`);
  - have a read-only root filesystem, `cap_drop: ALL` and `no-new-privileges`;
  - have memory and PID limits;
  - restart with `unless-stopped`;
  - log to json-file with rotation (10 MB × 5).
- **Startup order** (via health checks): the API becomes `healthy` (`/health/ready`: accepting
  jobs and the database answers), then the dashboard (`/api/live`), then Caddy.

## First deployment

```sh
cd deploy
cp api.env.example api.env && cp web.env.example web.env && chmod 600 api.env web.env
python -c "import secrets; print(secrets.token_urlsafe(48))"   # dashboard API token
python -c "import secrets; print(secrets.token_urlsafe(48))"   # UI_SESSION_SECRET
(cd ../web && npm ci && npm run hash-password)                 # UI_PASSWORD_HASH
# fill in both files: the same token in USERNAME_INTEL_API_KEYS=dashboard:<token> and UI_API_TOKEN
DASHBOARD_DOMAIN=dash.example.org TLS_MODE=you@example.org docker compose up -d --build
docker compose ps        # all three healthy
```

- **TLS:** `TLS_MODE` is passed to Caddy's `tls` directive: an e-mail address for ACME
  certificates, or `internal` for Caddy's local CA (testing only).
- **`UI_PUBLIC_ORIGIN`** must be exactly `https://<DASHBOARD_DOMAIN>` (with `:port` if not 443).
- **Secrets never pass through** a Dockerfile, a build argument, an image layer or a client
  bundle. Compose reads them from the env files at container start.
- **Quoting:** keep the scrypt hash single-quoted in `web.env`, because Compose would expand
  each `$` otherwise.
- **Validation:** both services validate their configuration at startup and refuse to run with
  missing or invalid values. Errors name the variable, never its value.

## Reverse-proxy trust

| Component | Client address it trusts | Configuration |
|---|---|---|
| Caddy | the TCP peer | no `trusted_proxies`, so a client's `X-Forwarded-*` headers are replaced |
| Dashboard | `X-Forwarded-For` entry number `UI_TRUSTED_PROXY_HOPS` from the right | `1` in `compose.yaml` (Caddy) |
| API | the TCP peer only | `uvicorn --no-proxy-headers` (in the image) |

- **Dashboard:**
  - With `UI_TRUSTED_PROXY_HOPS=0` (the default without Compose), forwarding headers are ignored
    and every client shares one login-limiter bucket.
  - Next.js passes a client-sent `X-Forwarded-For` through unchanged and route handlers can't see
    the TCP peer. The hop count is therefore only sound while the dashboard is reachable *only*
    through those proxies, so never publish port 3000.
  - If you add a CDN or load balancer in front of Caddy, configure Caddy's `trusted_proxies` with
    its exact addresses and raise `UI_TRUSTED_PROXY_HOPS` accordingly.
- **Never used for any decision:** `X-Forwarded-Host`, `X-Forwarded-Proto` and `Forwarded`. Host
  validation uses `UI_PUBLIC_ORIGIN`.

## Authentication, sessions and keys

**Dashboard sessions:**
- A session is a signed `__Host-ui_session` cookie whose ID must also be alive in the
  dashboard's in-memory registry.
- It ends on any of: logout; "Sign out everywhere" (Settings); `UI_SESSION_HOURS` (absolute);
  `UI_SESSION_IDLE_MINUTES` without a request; a dashboard restart.
- The registry holds at most 100 sessions; the oldest is dropped first.

**Rotating the operator password:**
1. Run `npm run hash-password` (or `npm run hash-password -- --cost 17` for N=2^17).
2. Put the result in `web.env`.
3. Run `docker compose up -d web`.

The restart ends every session, so nobody stays signed in under the old password. scrypt's
parameters live in the hash itself; verification accepts N from 2^10 to 2^20.

**Rotating `UI_SESSION_SECRET`:** change it in `web.env` and run `docker compose up -d web`.
Every cookie and CSRF token becomes invalid.

**Rotating the dashboard's API key:** generate a new token, put it in both `api.env`
(`dashboard:<new>`) and `web.env` (`UI_API_TOKEN`), then run `docker compose up -d api web`.
- **Effect:** keys are loaded only at API startup, so the old token stops working the moment the
  API restarts, and running scans are recorded as cancelled.
- **Ownership:** the principal name (`dashboard`) is the owner of the jobs, so history stays
  visible after rotation.
- **Limitation:** rotation without a restart is not supported.

**Revoking an API key:** remove its `name:token` entry from `USERNAME_INTEL_API_KEYS` and restart
the API. Also remove it from `USERNAME_INTEL_OPERATOR_PRINCIPALS`, otherwise startup fails
closed with "operator principal(s) without an API key". The revoked principal's jobs stay in the
database (owner-scoped); delete them with `db cleanup` once retention allows.

**What the API keeps and logs:** tokens are kept only as SHA-256 digests and compared in constant
time. Startup fails without at least one valid key. Raw tokens are never logged; only throttled
`auth.failure` events with the client address are.

## Browser security: the exact production policy

These headers apply to pages. Each response gets a fresh nonce, set by `web/src/proxy.ts`.

```
Content-Security-Policy: default-src 'self'; script-src 'self' 'nonce-<random>' 'strict-dynamic';
  style-src 'self' 'unsafe-inline'; img-src 'self' data:; font-src 'self'; connect-src 'self';
  frame-ancestors 'none'; form-action 'self'; base-uri 'none'; object-src 'none'
```

API routes (`/api/*`) get
`Content-Security-Policy: default-src 'none'; frame-ancestors 'none'; base-uri 'none'`.

Every response gets:

| Header | Value |
|---|---|
| `X-Content-Type-Options` | `nosniff` |
| `Referrer-Policy` | `no-referrer` |
| `X-Frame-Options` | `DENY` |
| `Permissions-Policy` | `camera=(), microphone=(), geolocation=(), payment=(), usb=()` |
| `Cross-Origin-Opener-Policy` | `same-origin` |
| `Cross-Origin-Resource-Policy` | `same-origin` |
| `Strict-Transport-Security` | `max-age=31536000`, added by Caddy, which terminates TLS |

**Why scripts need no `'unsafe-inline'`:**
- Next.js reads the nonce from the request's CSP header and puts it on every script it renders.
- `'strict-dynamic'` lets those scripts load the app's chunks.
- Every page renders per request, because a page prerendered at build time could not carry a
  nonce.
- Zod is configured `jitless`, so it never tries `new Function`.

**Why `style-src` keeps `'unsafe-inline'`:** React `style` attributes (progress bars) can't carry
nonces, and CSS can't run script. EventSource needs only `connect-src 'self'`.

**Verified in Chromium against the production build** (`next start` standalone and the full
Compose stack behind Caddy):
- no CSP violations on any page, and no console errors;
- live SSE progress worked;
- inline event handlers, `javascript:` URLs and `innerHTML` scripts were blocked.

## Logging and audit

- **API logs:** JSON lines with `USERNAME_INTEL_LOG_FORMAT=json`, the image default.
  `USERNAME_INTEL_LOG_LEVEL` can be DEBUG, INFO (default), WARNING or ERROR.
- **Dashboard logs:** JSON lines on stdout.
- **Fields:** every line has `ts`, `level`, `logger`, `msg`, and `request_id` when it belongs to a
  request.
- **Request correlation:** the dashboard generates the ID, sends it as `X-Request-ID`, and returns
  it in its own `X-Request-ID` response header. Search both services' logs for that value to
  follow one browser action end to end.

| Event | Where | Fields |
|---|---|---|
| `api.started` / `api.stopped` | API | sites, dataset version and SHA-256, number of principals |
| `job.created` / `job.cancel_requested` / `job.finished` | API | job_id, owner, checks / state, persisted |
| `job.interrupted` | API (startup recovery) | job_id, reason |
| `job.exported` | API | job_id, owner, format, bytes |
| `auth.failure`, `rate_limited` | API (throttled: one per key per minute) | client or owner, scope |
| access line (`username_intel.access`) | API | method, path **without query string**, status, duration_ms |
| `auth.login_succeeded` / `auth.login_failed` / `auth.login_rate_limited` | dashboard | client, session (12-hex one-way reference) |
| `auth.logout` / `auth.logout_all` | dashboard | session reference, number revoked |
| `csrf.rejected` | dashboard (throttled) | client, reason |
| storage errors (`username_intel.storage` / `username_intel.api`) | API | exception type only |

**Never logged:**
- passwords, API tokens, cookies or session IDs;
- raw headers or request/response bodies;
- searched usernames.

To keep it that way, three noisy sources are switched off:
- uvicorn's own access log, which includes query strings;
- aiosqlite and httpx below WARNING, because aiosqlite logs SQL *with parameters* at DEBUG;
- query strings in Caddy's access log, whose `username`/`site_id` parameters and request and
  response headers are deleted by its log filter.

**Log injection:** untrusted text is length-limited and control characters are escaped, so a
value can never start a new log line.

## SQLite: storage, backup and recovery

- **Files:** `/data/username-intel.db` with `-wal` and `-shm`, in the `api-data` volume.
- **Permissions:** the directory is 0700, and the database, WAL and SHM files are 0600, owned by
  uid 10001. The API process runs with `umask 077`, and every open re-tightens permissions that
  have loosened. Backups and the last-backup marker are 0600 too.
- **WAL:** one writer connection (WAL, `synchronous=NORMAL`) and one read-only reader. Committed
  data can live only in `-wal` until a checkpoint, so **never copy just the `.db` file**. The
  test suite demonstrates that such a copy loses committed jobs.

**Backup (online; the API keeps running):**

```sh
docker compose exec api username-intel db backup /data/backups/$(date -u +%Y%m%dT%H%M%SZ).db
docker compose cp api:/data/backups ./backups-$(date -u +%F)   # then move it off the host
```

`db backup` works as follows:
1. It uses SQLite's online backup API, which takes a consistent snapshot including committed WAL
   pages.
2. It writes to `<dest>.partial` and converts that to a self-contained single-file journal.
3. It runs a full `integrity_check` and `foreign_key_check`.
4. It sets 0600 and renames the file into place.
5. It records the backup in `username-intel.db.last-backup.json`, which feeds Settings and
   `/api/v1/status` ("Last backup").

It refuses to overwrite a file. Schedule it with cron or a systemd timer on the host, and keep
copies off the host: a backup on the same volume shares the same disk.

**Restore:**

```sh
# 1. rehearse into a scratch path while the API runs (never touches the live file)
docker compose exec api username-intel db restore /data/backups/X.db --database /tmp/restore-test/check.db
# 2. for real: stop the API, restore over the live file, start again
docker compose stop api
docker compose run --rm api username-intel db restore /data/backups/X.db --force
docker compose up -d
```

How `db restore` behaves:
- It verifies the backup (integrity, foreign keys, schema version not newer than the program)
  *before* touching the target.
- It writes to `<target>.restoring`, deletes the target's stale `-wal`/`-shm` files (they must
  never be replayed into the restored file), then renames into place.
- An existing target needs `--force`. You assert the API using it is stopped; the tool can't
  detect a running API.
- On the next start, jobs that were active in the backup become `interrupted`.

**Integrity checks:**
- `quick_check` runs at every API start; a corrupt file stops startup with
  `DatabaseCorruptError`.
- `docker compose exec api username-intel db check` runs the full checks (exit 1 with the problems
  listed).
- On corruption: stop the API, keep the damaged file for analysis, restore the newest good
  backup, start again.

**Migrations:** before migrating a database that already has data, the API writes a verified
backup `username-intel.db.pre-v<N>-<UTC time>.bak` next to it, and refuses to migrate if that
backup fails.

**Disk full and storage limits:**
- `SQLITE_FULL` → `DiskFullError`. The transaction rolls back, a new scan gets
  `507 storage_full`, and new scans are refused until the next maintenance run finds the database
  under `max_database_bytes`.
- Above `USERNAME_INTEL_STORAGE_MAX_DATABASE_BYTES` (2 GiB), new scans are also refused with 507.
- Running scans keep going in memory; if their final write fails, the terminal event says
  `"persisted": false` and an error is logged.
- `SQLITE_BUSY` after the 5 s busy timeout → `DatabaseBusyError` (503 `storage_unavailable`).
  This only happens if another process writes the file, which the deployment never does.

**Retention:** this is the Phase 5 policy (finished jobs are kept 30 days, with at most 500 per
owner and 1 M results in total; cleanup runs every 10 min). Run
`username-intel db cleanup --vacuum` to return free space to the OS.

## Monitoring

| Endpoint | Access | Answers |
|---|---|---|
| API `GET /health` | public (rate-limited), internal network only | `ok` / 503 `shutting_down`: liveness |
| API `GET /health/ready` | public (rate-limited), internal network only | `ready` / 503 `not_ready`: accepting jobs **and** the database answers |
| API `GET /api/v1/status` | bearer token of a principal in `USERNAME_INTEL_OPERATOR_PRINCIPALS` | version, uptime, dataset version, SHA-256 and site count, database size / WAL / free / limit, storage-full flag, storage errors since start, jobs by state (failures, interruptions), active jobs, open SSE streams, last backup |
| Dashboard `GET /api/live` | public | `ok`: the process serves requests (container health check) |
| Dashboard `GET /api/ready` | public | `ready` / 503: configuration valid and API ready (cached 5 s) |
| Dashboard Settings page | signed-in operator | the `/api/v1/status` numbers, session settings, "Sign out everywhere" |

The public endpoints reveal only ok/ready, never versions, paths or counts.

**Alert on:**
- `not_ready`;
- `storage_full` or `storage_errors > 0`;
- a growing `interrupted` or `failed` count;
- `last_backup` older than your RPO;
- bursts of `auth.login_failed` or `csrf.rejected`;
- disk usage of the volume.

## Supported limits

| Area | Limit (default) | Where |
|---|---|---|
| API request body | 16 KiB (413) | `Limits.max_request_bytes` |
| Dashboard JSON body | 16 KiB, login 4 KiB, `application/json` only (413/415) | `readJsonBody` |
| Edge request body | 64 KB | Caddyfile `request_body` |
| API rate limits | 120/min per principal (burst 30); 10 failed auths/min per address; 60/min public per address | `Limits` |
| Dashboard login | 5 per client per 15 min; 100 per 15 min in total | login route |
| Active scans | 2 per owner, 8 in total | `Limits` |
| Usernames per scan / concurrency | 5 / 8 | `Limits`, `UI_MAX_*` |
| SSE | 4 streams per owner, 300 s per stream (then reconnect), 32 MiB per relayed connection | `Limits`, `event-relay.ts` |
| Upstream responses in the BFF | 1 MiB JSON, 6 MiB export | `upstream.ts` |
| Export | 5 MiB | `Limits.max_export_bytes` |
| Events kept per job | 200 in memory, 500 stored | `Limits`, `StorageLimits` |
| Database | 2 GiB, then new scans get 507 | `StorageLimits` |
| Sessions | 100, 8 h absolute, 60 min idle | session registry, `UI_SESSION_*` |
| Containers | API 512 MiB, dashboard 384 MiB, Caddy 128 MiB; 256 PIDs each | `compose.yaml` |

**Under memory pressure** the container is OOM-killed and restarted (`unless-stopped`).
Unfinished scans become `interrupted` at the next API start, never silently lost or re-run.

## Shutdown and restarts

- **API:** `docker compose stop` sends SIGTERM, and uvicorn waits up to 10 s for open streams.
  The app then:
  1. stops accepting jobs (503);
  2. cancels active scans and records them as `cancelled`;
  3. ends SSE streams;
  4. closes the database.

  `stop_grace_period` is 20 s; verified exit code 0 with `api.stopped` logged.
- **Dashboard:** it exits on SIGTERM (exit code 143) without draining. It holds no state except
  sessions, which a restart ends by design, and open progress streams reconnect when it is back.
  Scans continue in the API.
- **API unavailable:** the dashboard shows `api_unavailable` and `/api/ready` answers 503.
- **Dashboard unavailable:** Caddy answers 502, and scans continue.

## Dependencies

- **Lockfiles:** `uv.lock` and `web/package-lock.json` are the source of truth. CI installs with
  `uv sync --frozen` / `npm ci` and fails on drift.
- **Updates:** dependabot opens grouped weekly PRs (Python, npm, Docker base images, GitHub
  Actions). A PR merges only after CI passes: tests three times, types, lint, `pip-audit`,
  `npm audit`, both images built.
- **httpx/httpcore:**
  - They are never bumped automatically. `PinnedTransport` replaces httpx's *private* `_pool` to
    install the DNS-pinning backend, and it refuses to start if that attribute changes.
  - Any bump needs `tests/test_transport.py` and `tests/test_url_policy.py` to pass, plus a manual
    review of httpx's transport and pool code.
  - Current pins: httpx 0.29.0 (`<0.30`), httpcore 1.0.9.
- **Audit on 2026-11-29:** `pip-audit --strict` found no known vulnerabilities (runtime and dev),
  and `npm audit` found 0 vulnerabilities.

## Transport security review (Phase 7)

**Reviewed:**
- the `PinnedTransport` / `PinnedBackend` integration;
- DNS resolution;
- IPv4/IPv6 validation;
- redirect policy;
- TLS verification;
- cancellation during the TLS handshake;
- socket cleanup.

Findings:

1. **Fixed (security):** `fec0::/10` (deprecated IPv6 site-local, RFC 3879) was classified
   `global`, so a resolver answer in that range would have been connected to. It is now `private`
   and refused, a one-line change in `url_policy.classify_address`.
   - *Regression test:* `test_classify_address[fec0::1-…]`, alongside new cases for scoped
     link-local, IPv4-compatible, local-use NAT64, IPv4-translated, documentation, discard-only,
     broadcast and benchmarking addresses.
2. **Documented, not changed:** a `Location` header that httpx can't parse (for example `//[::1`)
   makes `Fetcher.fetch` raise `httpx.InvalidURL` instead of returning "redirect rejected".
   - It fails closed: nothing is resolved or contacted.
   - The runner records an `error` result that stores only the exception type, never the
     attacker's text.
   - It is not a security defect, so the engine is unchanged.
   - *Regression test:* `test_unparseable_redirect_fails_closed`.
3. **Confirmed unchanged:**
   - every resolved address is validated (all must pass) and the socket connects to that exact
     IP, with SNI set to the hostname;
   - IPv4-mapped, NAT64, 6to4 and Teredo addresses are unwrapped;
   - `sni_hostname` overrides are refused;
   - environment proxies are ignored (`trust_env=False`);
   - TLS uses the system trust store with TLS 1.2 or newer, and certificate or hostname
     mismatches fail without retry;
   - the TCP socket is closed when the TLS upgrade fails *or is cancelled* (`_CloseOnFailedTls`);
   - every redirect hop is re-validated against the site's host scope, and cookies and
     authorization headers are dropped across hosts.
