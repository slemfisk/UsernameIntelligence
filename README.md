# Username Intelligence Platform

Checks where a username exists, driven by a community-maintained site dataset
(WhatsMyName-compatible). See [blueprint.md](blueprint.md) for the full design.

**Status: Phase 5.** This covers the dataset (Phase 1), the check engine (Phase 2), scan
orchestration and the CLI (Phase 3), the authenticated FastAPI service with SSE (Phase 4), and
durable SQLite history (Phase 5). It runs as a single process only; there is no frontend or
multi-user identity system. This is not production-ready; see
[Known limitations](#known-limitations).

## Command line

```powershell
uv run username-intel version
uv run username-intel sites list [--category social] [--nsfw] [--excluded]
uv run username-intel sites validate [--dataset data/sites.json] [--sha256 <hex>]
uv run username-intel scan alice bob --confirm-lawful-basis [--category coding] [--output scan.json]
uv run username-intel export scan.json --format csv --output scan.csv
```

`scan` refuses to run without `--confirm-lawful-basis`: only search for your own usernames or
where you have a lawful basis. It takes 1–10 usernames and validates all input before any network
request. By default it prints only `found` results (add `--all` for every result) and writes a
report only when `--output` is given. Ctrl+C cancels the scan, writes the partial report and exits
130. Exit codes: 0 ok, 1 dataset or report error, 2 invalid input or refused, 130 interrupted.

Reports carry the job ID, timestamps, dataset version and checksum, the configuration, counters,
and per check the verdict, confidence and evidence summaries. They never contain response bodies,
headers or cookies, and URL query strings in evidence are redacted. The CSV is UTF-8 with a BOM
(so Excel reads it) and neutralizes spreadsheet formulas.

## Requirements

- Windows 11 / PowerShell 7 (Linux/macOS work too)
- Python 3.12+
- [uv](https://docs.astral.sh/uv/) (recommended) or plain `pip`

## Setup

```powershell
# with uv: creates .venv and installs runtime + dev dependencies
uv sync

# or with pip
py -3.12 -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -e . pytest ruff mypy types-jsonschema trustme
```

## Everyday commands

```powershell
uv run pytest                 # tests
uv run ruff check .           # lint
uv run ruff format .          # format
uv run mypy                   # strict type check (src + tests)

uv run python -m username_intel.dataset validate data/sites.json
uv run python -m username_intel.dataset validate data/sites.json --sha256 <hex>   # pinned
uv run python -m username_intel.dataset schema data/schema.json                   # regenerate
```

`validate` exits with code 0 when the dataset is valid and 1 otherwise. Errors go to stderr, one
per line, with the JSON path and the site name, for example `sites[1] (GitLab).e_code: '200' is not of type 'integer'`.

## Layout

```
data/sites.json               site dataset (seed: 1 site)
data/schema.json              JSON Schema, generated; do not edit by hand
src/username_intel/models.py  Pydantic models: Site, Rate, Dataset + enums
src/username_intel/dataset.py loading, schema validation, checksum, CLI
src/username_intel/engine/    check engine (Phase 2), see below
src/username_intel/scan/      registry, job, runner, results, export (Phase 3)
src/username_intel/cli.py     username-intel command line
tests/                        pytest suite; mock_server.py = local HTTPS mock + fake DNS
```

## Dataset format

The format is a superset of WhatsMyName `wmn-data.json`. The top-level keys are `license`, `authors`,
`categories` and `sites`. Each site has the WMN fields (`name`, `uri_check`, `uri_pretty`,
`post_body`, `headers`, `strip_bad_char`, `e_code`, `e_string`, `m_code`, `m_string`, `known`,
`cat`, `valid`, `protection`) plus these optional extensions: `min_len`, `max_len`, `charset`,
`rate`, `last_verified`, `verified_by` and `status`.

The **Pydantic models are the single source of truth**. `data/schema.json` is generated from them,
and a test fails if the committed copy is stale. Point your editor at it for autocompletion.

### Validation

Loading runs three stages. Each stage reports every problem it finds before failing:

1. **Parse.** The file must be UTF-8 JSON (a BOM is accepted) and may not repeat a key.
2. **JSON Schema** (structure). Fields need the right types (strict: `"200"` is not an int), no
   unknown fields are allowed, status codes must be 100–599, URLs must be `http(s)`, categories and
   protections come from enums, and lists must be non-empty and unique.
3. **Semantic rules** (Pydantic):
   - `{account}` must appear in `uri_check`, or in `post_body` for POST sites. `post_body` requires `headers`.
   - When `e_code == m_code`, `e_string` must be non-empty and must differ from `m_string`.
   - `min_len` may not exceed `max_len`, and `charset` must be a valid regex.
   - Every `known` account must satisfy the site's own `charset`, `min_len` and `max_len`.
   - `categories` must list every category, and site names must be unique (case-insensitive).

**Warnings** are non-fatal quality rules from the blueprint. They are reported but don't fail
validation, because the upstream WMN data breaks some of them: fewer than 2 `known` accounts, an
empty `e_string`, or `e_code == m_code` with an empty `m_string`.

### Checksum and version

`load_dataset()` returns a `LoadedDataset` with these fields:

- `sha256`: SHA-256 of the *canonical* JSON (sorted keys, compact, UTF-8). Formatting, key order,
  CRLF line endings (Git on Windows) and a BOM don't change it; any content change does.
- `version`: the first 12 hex characters of `sha256`. Use it to stamp exports and results.
- `warnings`: the lint warnings described above.

Pass `expected_sha256=` (CLI: `--sha256`) to pin an exact dataset. If the content differs, loading
raises `ChecksumMismatchError`.

```python
from username_intel.dataset import load_dataset

loaded = load_dataset("data/sites.json")
print(loaded.version, len(loaded.dataset.sites))
```

## Check engine (`username_intel.engine`)

```python
from username_intel.dataset import load_dataset
from username_intel.engine.check import check_site
from username_intel.engine.transport import Fetcher
from username_intel.engine.url_policy import HostAllowlist, UrlPolicy

sites = load_dataset("data/sites.json").dataset.sites
policy = UrlPolicy(HostAllowlist.from_sites(sites))  # hosts come from the dataset only
async with Fetcher(policy) as fetcher:  # uses the process-wide scheduler
    result = await check_site(sites[0], "octocat", fetcher, job="search-1")
```

| Module | Responsibility |
|---|---|
| `builder.py` | Normalizes the username (NFC, trimmed; rejects control characters, whitespace and dot-only names). Applies `strip_bad_char`, `charset` and length limits. Fills `{account}` with `str.replace`: percent-encoded in URLs, a DNS label in hostnames, JSON- or form-escaped in POST bodies. Rejects hop-by-hop or `Host` headers in site definitions |
| `url_policy.py` | Exact host allowlist (plus exactly one label under `{account}.<parent>` templates). https only, port 443, no credentials or IP literals. Classifies addresses: loopback, private, link-local, multicast, reserved, CGNAT, and IPv4 embedded in IPv6 are rejected. Provides `PinnedBackend` |
| `scheduler.py` | One shared `Scheduler`: global limit, per-host limit, per-host start-to-start interval, round-robin across jobs, `pause_host()` for Retry-After |
| `transport.py` | `PinnedTransport` (httpx) and `Fetcher`. Separate connect/read/write/pool timeouts, a total deadline per attempt, a 2 MiB body cap, manual redirects (each hop re-validated, loops and over-long chains stopped), and retries for timeouts, connection errors, 429 and 5xx. Policy violations, TLS errors and challenges are never retried. No cookies are kept |
| `blocking.py` | CAPTCHA, Cloudflare/AWS WAF/DDoS-Guard/Anubis challenges, login redirects, 401 and 429. Definitive markers produce `blocked`; suggestive ones only lower confidence. Nothing tries to bypass protection |
| `detection.py` | Status, JSON-structural, HTML-structural and substring signatures, soft-404, redirect-away, and generic-response comparison against a random control username. Verdicts: `found`, `not_found`, `unknown`, `blocked`, `error` |
| `confidence.py` | Fixed per-signal weights with noisy-OR scoring and an explanation for every contribution. It is **not** an identity probability |
| `check.py` | Glue for one site and one username |

**DNS rebinding:** names are resolved only inside `PinnedBackend.connect_tcp`. Every returned address
must pass the policy, and the socket is opened to that validated IP. httpcore then starts TLS with
the original hostname, so SNI and certificate checks are unchanged. No second lookup happens
between validation and connect.

## Scan orchestration (`username_intel.scan`)

```python
from username_intel.engine.transport import Fetcher
from username_intel.scan.export import build_report, write_json
from username_intel.scan.job import ScanConfig
from username_intel.scan.registry import SiteRegistry
from username_intel.scan.runner import ScanRunner

registry = SiteRegistry.from_path("data/sites.json")  # validated dataset; checksum kept
async with Fetcher(registry.policy) as fetcher:  # application-wide scheduler
    runner = ScanRunner(registry, fetcher)
    job = runner.start(ScanConfig(usernames=("alice",)), on_progress=print)
    await job.wait()  # or job.cancel()
    write_json(build_report(job), "scan.json")
```

| Module | Responsibility |
|---|---|
| `registry.py` | Enabled sites indexed by stable slug ID and by category. Excludes disabled sites and sites the builder rejects under the URL policy. Carries the dataset checksum and version. NSFW sites are opt-in |
| `job.py` | `ScanConfig` (1–10 normalized, de-duplicated usernames; categories; concurrency 1–64) and `ScanJob` (ID, timestamps, state, checksum, results, `cancel()`, `wait()`, `progress()`) |
| `runner.py` | Validates and plans before creating any task, then runs N named workers per job in a `TaskGroup`. Every request goes through the fetcher's shared scheduler, with the job ID as the fairness key |
| `results.py` | `ScanRecord`, `SkippedCheck`, `ResultAggregator` (verdicts kept exactly; skips counted separately) and `JobProgress` |
| `export.py` | `ScanReport` (versioned and validated), JSON/CSV writers, `load_report()` |

## HTTP API (`username_intel.api`)

```powershell
$env:USERNAME_INTEL_API_KEYS = "alice:<32+ char token>,bob:<another token>"   # or USERNAME_INTEL_API_TOKEN
uv run uvicorn username_intel.api.app:create_app --factory --timeout-graceful-shutdown 10
```

The service refuses to start without at least one valid key. Tokens must be 32–512 characters;
only their SHA-256 digests are kept in memory, and they never appear in logs or errors. Optional
settings: `USERNAME_INTEL_DATASET`, `USERNAME_INTEL_DATASET_SHA256`, and
`USERNAME_INTEL_LIMIT_<NAME>` for any limit below.

| Method and path | Auth | Purpose |
|---|---|---|
| `GET /health` | public | `{"status": "ok"}` or 503 `shutting_down`; exposes nothing else |
| `GET /health/ready` | public | `ready`, or 503 `not_ready` (not accepting jobs, or the database doesn't answer) |
| `GET /api/v1/status` | operator | Operational numbers for `USERNAME_INTEL_OPERATOR_PRINCIPALS` only (see `docs/operations.md`) |
| `GET /api/v1/sites` | bearer | Enabled sites (`category`, `include_nsfw`, `offset`, `limit`) |
| `GET /api/v1/categories` | bearer | Categories with site counts |
| `POST /api/v1/jobs` | bearer | Start a scan: `{"usernames": [...], "categories": [...], "include_nsfw", "with_control", "concurrency"}`. Returns 201 with a `Location` header |
| `GET /api/v1/jobs` | bearer | The caller's jobs, newest first (`offset`, `limit`, repeatable `state`) |
| `GET /api/v1/jobs/{id}` | owner | Status, progress and `owner` |
| `GET /api/v1/jobs/{id}/events` | owner | Server-Sent Events |
| `POST /api/v1/jobs/{id}/cancel` | owner | Cancel; idempotent, returns 202 |
| `GET /api/v1/jobs/{id}/results` | owner | Paginated results (`offset`, `limit`, exact-match `verdict`, `username`, `site_id`, `category`) |
| `GET /api/v1/jobs/{id}/export` | owner | `?format=json` or `csv` download |

OpenAPI is served at `/openapi.json` and `/docs`. Every error uses one envelope,
`{"error": {"code", "message", "details"?}}`, and validation details never echo the input.

**Auth and ownership:**
- Each configured key is one principal, and the principal's name owns the jobs it creates.
- These are static API keys, not user accounts.
- Another owner's job, an unknown ID and a malformed ID all return the same `404 job not found`.

**Default limits** (all enforced server-side before any task is created):

| Limit | Default | Limit | Default |
|---|---|---|---|
| Active jobs per owner | 2 | Requests per principal | 120/min, burst 30 |
| Active jobs, global | 8 | Failed auths per address | 10/min, burst 5 |
| Usernames per job | 5 | `/health` per address | 60/min, burst 20 |
| Concurrency per job | 8 | Open SSE streams per owner | 4 |
| Page size | 50 (max 200) | SSE stream duration | 300 s, then reconnect |
| Request body | 16 KiB | Events kept per job | 200 |
| Export size | 5 MiB | Finished jobs kept | 1 h, max 20 per owner |

**SSE:**
- **Framing:** each event is `id: <n>` / `event: <type>` / `data: <json>`, where the JSON is
  `{id, job_id, type, timestamp, data}`.
- **Event types:** `job_started`, `progress` (throttled to 2 per second; the last one is always
  sent), `job_completed`, `job_failed`, `job_cancelled`, and `heartbeat` every 15 s (without an
  `id:` line).
- **Reconnect:** send `Last-Event-ID` and the stream resumes after that event. If those events
  were already evicted, a `progress` snapshot with `"resync": true` comes first.
- **End of stream:** the stream ends after the terminal event or after 300 s. A client
  disconnecting never cancels the job.

**Shutdown:** the service stops accepting jobs (503), cancels active jobs, waits up to 5 s,
publishes their terminal events, ends SSE streams, and closes the HTTP client. Jobs and results
are kept in SQLite (see below).

## Durable storage (`username_intel.storage`)

The API keeps every job, result, skipped check and event in SQLite (`USERNAME_INTEL_DATABASE`,
default `var/username-intel.db`), so history survives restarts.

```powershell
uv run username-intel db migrate        # create or upgrade the schema
uv run username-intel db status         # size, row counts, limits
uv run username-intel db cleanup --vacuum
uv run username-intel jobs list [--owner alice] [--state interrupted]
uv run username-intel jobs show <job_id>
uv run username-intel jobs export <job_id> --format csv --output scan.csv
uv run username-intel sites assign-ids --dataset data/sites.json --output data/sites.json
```

**Schema.** The tables are `jobs`, `results`, `skipped_checks`, `job_events`, `dataset_versions` and
`site_identities`. They are STRICT tables with foreign keys (`ON DELETE CASCADE`), unique
constraints, CHECK constraints for states, verdicts, event types and JSON size limits, and indexes
for owner lookup, result pagination and event replay. Migrations are ordered, each runs in its own
transaction, and they are tracked in `PRAGMA user_version` and `schema_migrations`. A database
whose schema is newer than the code is refused.

**Connections.** There is one writer connection (WAL mode, `synchronous=NORMAL`, foreign keys,
busy timeout) whose explicit transactions are serialized by a lock, and one read-only reader, so
reads never see uncommitted writes. Every query runs on aiosqlite's thread, never on the event
loop. An integrity check runs on open; a corrupt file stops startup with a clear error.

**Lifecycle.**
- The job and its `job_started` event are committed *before* the scan starts.
- New results, skipped checks, events and counters are written in batches: at most once per
  `flush_interval_seconds`, or sooner when a batch fills. Each batch is one transaction.
- The final batch, the terminal state and the terminal event commit together. SSE clients see the
  terminal event only after that commit. If it can't be saved, the event says
  `"persisted": false` and an error is logged.

**Restart recovery.** Jobs left `pending` or `running` by a previous process become `interrupted`
and get a terminal `job_interrupted` event. Partial results are kept, and nothing is restarted. A
clean shutdown records active jobs as `cancelled`.

**SSE after a restart.**
- **Replay:** stored events are replayed, and `Last-Event-ID` works across restarts.
- **Trimmed history:** if the requested events were trimmed, a `"resync": true` snapshot comes
  first.
- **ID numbering:** a `job_interrupted` event's ID is the last saved ID plus 1,000, so it can't
  collide with IDs a client saw from events that were never saved.

**Retention** (all values set through `USERNAME_INTEL_STORAGE_<FIELD>`):

| Setting | Default |
|---|---|
| Finished jobs kept for | 30 days |
| Finished jobs per owner | 500 |
| Stored results, total | 1,000,000 (oldest finished jobs are removed first) |
| Events per job | 500 |
| Database size threshold | 2 GiB (new jobs get 507 above it) |
| Cleanup interval | 10 minutes |

Cleanup only deletes jobs whose stored state is terminal, never jobs running in this process,
and it runs in one transaction serialized with all job writes.

**Stable site IDs.** A site may set an explicit `"id"` in the dataset; otherwise its ID is derived
from its name, exactly as before. `sites assign-ids` writes every current ID into the dataset
without changing any of them. After that, a rename keeps the ID. An explicit ID that collides with
another site's ID is a validation error. On startup the database records each site's identity and
logs renames, plus "probable renames": a site that disappeared while a new ID with the same URL
template appeared. Stored results always keep the site name recorded when the check ran.

## Dashboard (`web/`)

A Next.js (App Router, TypeScript strict, Tailwind) operator dashboard for one operator. The
browser talks only to the dashboard's own route handlers (a backend-for-frontend, BFF). Those
handlers call the API with a bearer token that stays on the server.

```powershell
cd web
npm ci
npm run hash-password                # prompts for the operator password, prints UI_PASSWORD_HASH
copy .env.example .env.local         # fill in UI_API_TOKEN, UI_SESSION_SECRET, UI_PASSWORD_HASH
npm run build; npm start             # serves http://127.0.0.1:3000
```

| Variable | Purpose |
|---|---|
| `UI_API_BASE_URL` | API origin (origin only, no path). The dashboard never calls anything else |
| `UI_API_TOKEN` | One API key from `USERNAME_INTEL_API_KEYS`; its principal owns every dashboard scan |
| `UI_SESSION_SECRET` | 32+ random characters; signs session cookies and CSRF tokens |
| `UI_PASSWORD_HASH` | scrypt hash from `npm run hash-password` |
| `UI_PUBLIC_ORIGIN` | The dashboard's public origin; required unless it's only opened on a loopback address |
| `UI_MAX_USERNAMES`, `UI_MAX_CONCURRENCY` | Form limits (default 5 and 8); keep them at or below the API's limits |
| `UI_SESSION_HOURS`, `UI_SESSION_IDLE_MINUTES` | Absolute session lifetime (8 h) and idle timeout (60 min), enforced server-side |
| `UI_TRUSTED_PROXY_HOPS` | Reverse proxies in front that set `X-Forwarded-For` (0 = ignore the header; 1 behind Caddy) |
| `UI_API_TIMEOUT_MS` | Upstream timeout (10 s) |

None of these may be prefixed `NEXT_PUBLIC_`. `npm run check:secrets` builds with sentinel values
and fails if any of them reaches the client bundle. If a variable is missing or invalid, the page
says "The dashboard is not configured." The server log names the variable but never its value.

**Pages:**
- **Overview:** API status, job counts, recent scans, dataset version.
- **New scan:** up to 5 usernames (URLs are rejected), categories from the API, concurrency, and
  an acceptable-use acknowledgement.
- **Live scan:** progress over SSE, found accounts, and cancel with confirmation.
- **Results:** filters by verdict, username, category and site, with evidence, plus a profile
  link only when the API stored a URL.
- **History:** state filters (including `interrupted`), duration, counts, dataset and exports.
- **Settings:** connectivity, dataset, limits, the identity model and known limitations.

**Identity model.** A dashboard session and an API principal are different things:

- **Dashboard session:** proves someone knew the operator password. The session cookie is
  `__Host-ui_session`: HttpOnly, Secure, `SameSite=Strict`, HMAC-signed, expiring.
- **API principal:** every request the dashboard makes uses the same API key, so the API sees one
  principal and every session sees the same jobs.
- **Consequence:** this is not per-user identity, auditing or access control. Use separate
  deployments with separate keys if you need separate owners.

**BFF rules:**
- **Fixed upstream paths:** the API origin comes from configuration, and job IDs must be 32
  lowercase hex characters. There is no generic proxy.
- **Allowlisted query parameters:** they are validated with Zod.
- **Headers sent upstream:** only `Authorization`, `Accept`, `Content-Type` and `Last-Event-ID`.
- **Redirects:** refused.
- **Timeouts and size caps:** 1 MiB for JSON, 6 MiB for exports, 32 MiB per SSE connection.
- **Errors:** upstream errors become a fixed set of codes. An API auth failure appears as a 502
  `api_auth_failed`, never as the API's 401, and internal details are never forwarded.
- **State-changing requests:** they need a same-origin `Origin` header and an `X-CSRF-Token`
  bound to the session.
- **Login:** rate-limited (5 attempts per 15 minutes per client, 100 in total).
- **Sessions:** revocable. A signed cookie must also be alive in the server-side registry; see
  logout, "Sign out everywhere" and the idle timeout.
- **Response headers:** a nonce-based CSP with no `'unsafe-inline'` scripts, plus
  `X-Frame-Options: DENY`, `Referrer-Policy: no-referrer`, `nosniff` and CORP/COOP. The exact
  policy is in `docs/operations.md`.

**Live progress.**
- **Relay:** the browser's `EventSource` connects to `/api/jobs/{id}/events`. The relay checks the
  session, forwards `Last-Event-ID`, and passes the API's SSE bytes through unbuffered.
- **Disconnects:** when the browser disconnects, the upstream request is aborted. That never
  cancels the scan.
- **Client handling:** the client ignores replayed IDs, applies `resync` snapshots without moving
  its cursor, and closes the stream after the terminal event.
- **Fallback:** while the stream is down, the page polls the job every 5 s.

**Development and checks:**

```powershell
uv run python tests/dev_stack.py --port 8765 --token <32+ chars>   # real API on local mock sites
cd web; npm test; npm run typecheck; npm run lint; npm run build; npm run check:secrets
```

`tests/dev_stack.py` runs the real API, engine and SQLite against a local HTTPS mock server and fake
DNS, so it never contacts external sites. It's for development only.

## Detection quality (`username_intel.evaluation`)

- **Benchmark:** `username-intel quality benchmark` replays a labeled synthetic corpus (59
  fixtures, 16 sites, 7 languages, no network) through the real detection code. It reports
  precision, recall, F1, accuracy, and the unknown, blocked and error rates, overall and per site,
  category, language, signature and scenario.
- **Never counted as negatives:** `unknown`, `blocked` and `error`.
- **Confidence:** a heuristic evidence strength, not a probability. The report says whether
  calibration is statistically justified (for synthetic data it never is).
- **Dataset audit:** `username-intel dataset audit` lists dataset errors, security exclusions and
  quality warnings, read-only.
- **Live evaluation:** `quality live` is allowlisted, explicitly authorized, and stops at the first
  block.
- **New dataset metadata:** `languages` and `soft_404` drive multilingual and site-specific
  not-found detection.
- **Explanations:** every result now carries a structured `explanation` (the rule applied, and
  the decisive and conflicting signals).

Phase 9 additions:
- **Holdout corpus:** `quality benchmark --corpus holdout` runs 118 cases in 12 languages, written
  after the rules were frozen. It is reported separately from the original corpus, with 95%
  Wilson intervals.
- **Dataset readiness:** `dataset readiness` reports per-site readiness. No site is ever called
  verified without live evidence.

Phase 10 additions:
- **Response integrity:** a body that declares or looks like JSON must be one complete, valid
  document; otherwise the result is `unknown` (rule `response_truncated` / `response_invalid`).
- **Matching:** not-found phrases match without accents, still whole-word and only in the
  site's declared languages, and "404 | Site" titles count.
- **Frozen labels:** a label digest per corpus is pinned in the tests and printed in every
  report.
- **Readiness:** `verified` needs complete metadata (including the new optional `missing_test`
  accounts) and a clean live report of the exact dataset version. Readiness is in the API
  (`GET /api/v1/datasets/readiness`) and on the dashboard's Dataset page.
- **Live evaluation:** it needs a written authorization record with validity dates and approved
  hosts. It stops on access denial, unexpected redirects or repeated server errors.

`docs/detection-quality.md` covers the corpus, the metric definitions, the confidence
methodology, the regex limits, and every change to result semantics.

## Release readiness (Phases 9–10)

- **`docs/release-readiness.md`:** the versioned release assessment, with findings by severity,
  evidence and remediation, and the release blockers.
- **`docs/security-review.md`:** the package for an independent external assessment, which has
  not taken place yet.
- **`deploy/tests/integration.sh`:** builds the real images and tests the full stack behind
  Caddy (SSE, graceful shutdown, encrypted backup and restore) against local mock sites only.
- **`docs/phase-10/`:** the Phase 10 release qualification documents:
  - repository audit;
  - independent validation procedure;
  - dataset readiness;
  - live evaluation protocol;
  - hosted CI;
  - external assessment scope;
  - operational readiness;
  - dashboard review.
- **Decision:** the current decision and its blockers are at the top of
  `docs/release-readiness.md`.

## Deployment, operations and security

- **`deploy/`:** a single-instance Docker Compose deployment: Caddy (TLS, HSTS) → dashboard → API
  (one uvicorn worker) → SQLite volume. The API and the dashboard publish no ports.
- **`docs/operations.md`:**
  - setup and the reverse-proxy trust configuration;
  - password, session-secret and API-key rotation and revocation;
  - the exact CSP;
  - audit events and log fields;
  - WAL-consistent backup and restore (`username-intel db backup|restore|check`);
  - disk-full behaviour, monitoring endpoints, supported limits, the dependency policy and the
    transport review.
- **`docs/threat-model.md`:** 19 threats, each with its attack surface, existing protection,
  remaining weakness, required mitigation and regression tests.
- **`.github/workflows/ci.yml`:**
  - lint, types and tests (the Python suite three times);
  - `pip-audit` and `npm audit`;
  - the bundle secret scan;
  - both images built and checked for env files.

## Known limitations

- **httpx internals:** `PinnedTransport` replaces httpx's private `_pool` because httpx exposes no
  network-backend hook. It fails closed if that attribute changes, and httpx is pinned `<0.30`.
- **Excluded or unusable sites:** plain-`http://` sites (6 in WMN) can't be checked. Redirects to a
  host the site doesn't declare (e.g. `github.com` → `www.github.com`) aren't followed and give
  `unknown`.
- **Heuristic weights:** confidence weights are uncalibrated heuristics (see
  `docs/detection-quality.md`). Not-found phrases cover 12 languages, chosen by each site's
  `languages` metadata (English without it). Generic-response detection needs
  `with_control=True`, which doubles the requests.
- **Body cap:** the size cap counts decoded bytes. `Accept-Encoding: identity` is requested, but a
  server that compresses anyway can briefly expand one chunk in memory before the cap trips.
- **Scheduler state:** fairness is per-process and in-memory, with no persistence or cross-process
  coordination. Queue scans are linear.
- **Retry-After cap:** a value above `max_retry_after` (60 s) pauses the host but the request gives up.
- **Scan jobs:** they live in memory only, with no persistence or resume. The CLI handles one scan
  per process; concurrent jobs share a scheduler only within one process.
- **Unvalidated per-site limits:** `Rate` limits from the dataset and the scheduler defaults (20
  global, 2 per host, 0.5 s interval) haven't been tuned against real sites.
- **Site IDs:** IDs are slugs of site names, so renaming a site changes its ID. Names whose
  transliteration drops letters get a hash suffix.
- **Static API keys:** there are no user accounts, roles or expiry. Rotating or revoking a key
  means editing the env file and restarting the API (`docs/operations.md`).
- **One process only:** job history survives restarts, but live progress, rate limits and SSE
  counters are in memory. Run exactly one API process per database: multiple workers or replicas
  would neither share limits nor coordinate jobs.
- **Interrupted jobs aren't resumed:** a restart marks them `interrupted` and nothing re-runs them.
- **Crash window:** events and results produced after the last batch write (at most about a
  second, by default) are lost in a crash. The job is still marked `interrupted`, never
  `completed`.
- **Database file:** the file holds the usernames that were searched. The API keeps it and its
  WAL/SHM owner-only (0600) on POSIX systems; on Windows, permissions come from the directory's
  ACLs.
- **Client addresses:** the API keys its per-address limits on the TCP peer and never trusts
  forwarding headers (`--no-proxy-headers`). It is not browser-facing; the dashboard is its only
  client.
- **Shutdown and open streams:** uvicorn waits for open SSE streams during shutdown. Use
  `--timeout-graceful-shutdown`.
- **No TLS:** the service doesn't terminate TLS itself; put it behind a TLS-terminating proxy.
- **`/docs` assets:** Swagger UI loads its assets from a public CDN in the viewer's browser.
- **Not for public exposure:** the API has rate limits but no CAPTCHA or human verification,
  and no lawful-basis confirmation step like the CLI's. Expose it only to trusted, authorized
  clients.
- **Dashboard: one operator, one principal.** There is one password and no user accounts. Every
  session acts as the same API principal.
- **Dashboard sessions:** the session registry and the login limiter live in the dashboard
  process's memory. A restart signs everyone out and resets the limiter.
- **Login limiter and proxies:** it trusts `X-Forwarded-For` only as far as
  `UI_TRUSTED_PROXY_HOPS` says, which is sound only if the dashboard can't be reached around
  those proxies.
- **Dashboard CSP:** `style-src` still allows `'unsafe-inline'` (React style attributes), and
  `'strict-dynamic'` trusts scripts that already-trusted code creates.
- **Operator status:** it is shown only if the dashboard's key is listed in
  `USERNAME_INTEL_OPERATOR_PRINCIPALS`.
- **Dashboard 404 status:** an unknown job renders the "not found" page with HTTP 200 and a
  noindex tag, because Next.js streams dynamic pages before `notFound()` runs.
- **Dashboard TLS:** the dashboard serves plain HTTP. Put it behind TLS; `__Host-` cookies
  require `Secure`.

## Using WhatsMyName data

WMN `wmn-data.json` validates as-is. It is licensed **CC BY-SA 4.0**, so if you import it, keep its
`license` and `authors`, add a `NOTICE.md` crediting WebBreacher/WhatsMyName, and share the
dataset under the same license.
