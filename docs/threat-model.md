# Threat model

Scope: the supported deployment in `deploy/` (one host: Caddy → dashboard → API → SQLite),
operated by one person. Readers: operators and reviewers.

**Assets:**
- the operator password and session;
- the API bearer token(s);
- the scan database, which holds searched usernames, results and evidence;
- the host's network position (the API makes outbound requests);
- availability.

**Trust boundaries:**
1. The browser and the internet → Caddy.
2. Caddy → the dashboard, on the `edge` network.
3. The dashboard → the API, on the `internal` network, which has no internet route.
4. The API → the sites it checks, on the `egress` network.
5. The operator's shell → the containers and the database files.

A passing regression test shows that one specific attack is refused. It does not prove the
threat is gone. "Remaining weakness" lists what is still open.

---

### 1. Unauthenticated access
- **Surface:** every dashboard page and `/api/*` route; the API's `/api/v1/*`.
- **Protection:**
  - **Dashboard:** `proxy.ts` filters early, and every route handler and the dashboard layout
    re-check the session. The session must be signed *and* still alive in the server-side
    registry.
  - **API:** every endpoint except `/health` and `/health/ready` needs a bearer token, and the
    API port is not published.
  - **Public routes:** `/login`, `/api/auth/login`, `/api/live` and `/api/ready` reveal nothing
    beyond ok/ready.
- **Remaining weakness:** one shared password; there are no per-user accounts and no MFA.
- **Mitigation:** use a long password. For more than one operator, put an identity-aware proxy in
  front, or build per-user accounts (not implemented).
- **Tests:**
  - `web/tests/bff/routes.test.ts` "authentication";
  - `web/tests/bff/hardening.test.ts` "API routes: 401 JSON without a session";
  - `tests/test_api.py::test_missing_token_is_rejected` and `test_invalid_tokens_are_rejected`.

### 2. Brute-force login
- **Surface:** `POST /api/auth/login` (public) and the API's bearer check.
- **Protection:**
  - **Dashboard:** scrypt (N=2^15 by default, configurable with `--cost`). Login is limited to
    5 attempts per client per 15 minutes, plus a global cap of 100 per 15 minutes, and every
    failure is audited.
  - **API:** a token-bucket limit per client address on failed authentication; tokens are 32 or
    more random characters.
- **Remaining weakness:**
  - The limiters live in memory, so a restart resets them.
  - The global cap lets an attacker lock the operator out for up to 15 minutes, a deliberate
    trade-off.
- **Mitigation:** a password of 12 or more random characters, alerting on
  `auth.login_failed` / `auth.login_rate_limited`, and optionally fail2ban on the Caddy logs.
- **Tests:**
  - `web/tests/bff/routes.test.ts` "rate-limits repeated attempts per client";
  - `web/tests/bff/hardening.test.ts` "without a proxy, rotating X-Forwarded-For buys no extra
    login attempts";
  - `tests/test_api.py::test_failed_authentication_locks_out_the_address`.

### 3. Session theft
- **Surface:** the session cookie.
- **Protection:**
  - **Cookie:** `__Host-ui_session`, HttpOnly, Secure, `SameSite=Strict`, HMAC-signed and
    compared in constant time (`crypto.subtle.verify`, canonical encoding only).
  - **Server-side registry:** enforces absolute expiry (`UI_SESSION_HOURS`) and an idle timeout
    (`UI_SESSION_IDLE_MINUTES`).
  - **Revocation:** logout revokes the session server-side, and "sign out everywhere" revokes
    them all. A new login never keeps a session ID it was presented with.
  - **Leak resistance:** the strict CSP limits script injection that could act with the session,
    and logs only hold a 12-hex one-way reference to it.
- **Remaining weakness:** a stolen cookie works until it expires, idles out or is revoked. There
  is no device binding.
- **Mitigation:** use "sign out everywhere" after a suspected theft, keep the idle timeout short,
  and use TLS only (the cookie's `Secure` attribute and HSTS).
- **Tests:**
  - `web/tests/bff/hardening.test.ts` "revocable sessions" (7 cases);
  - `web/tests/bff/routes.test.ts` "sets a hardened session cookie on success";
  - `web/tests/unit/security.test.ts` "sessions".

### 4. Cross-site request forgery (CSRF)
- **Surface:** every state-changing BFF route: login, logout, logout-all, create job, cancel.
- **Protection:**
  - **Cookie:** `SameSite=Strict`.
  - **Origin check:** `Origin` must equal `UI_PUBLIC_ORIGIN` (or match a loopback `Host`), and
    `Sec-Fetch-Site` must be same-origin when present.
  - **Token:** a per-session CSRF token (an HMAC of the session ID), required in a header.
  - **Login:** login also requires the same-origin check (login CSRF).
- **Remaining weakness:** none known for the routes listed.
- **Mitigation:** keep every new state-changing route behind `requireCsrf`.
- **Tests:**
  - `web/tests/bff/routes.test.ts` "CSRF and origin checks on state-changing requests";
  - `web/tests/bff/hardening.test.ts` "sign out everywhere needs CSRF like any state change";
  - "CSRF rejections are logged, at most once a minute per client".

### 5. Cross-site scripting (XSS)
- **Surface:** text that comes from scanned sites (result evidence, profile URLs) and is shown in
  the dashboard.
- **Protection:**
  - **Rendering:** React escapes all text, and the app never uses `dangerouslySetInnerHTML`.
  - **Profile URLs:** only `http:` and `https:` profile URLs are accepted (Zod `SafeUrl`), and
    links use `rel="noopener noreferrer nofollow"`.
  - **CSP:** the page CSP has a per-response nonce plus `'strict-dynamic'`, and no
    `'unsafe-inline'` for scripts. `object-src 'none'`, `base-uri 'none'`,
    `frame-ancestors 'none'`.
  - **Checked in a real browser:** inline event handlers, `javascript:` URLs and
    `innerHTML` scripts are blocked.
- **Remaining weakness:**
  - `style-src` keeps `'unsafe-inline'` (React style attributes).
  - `'strict-dynamic'` trusts scripts that already-trusted code creates through DOM APIs.
- **Mitigation:** keep untrusted HTML out of the DOM, and review any new script loading.
- **Tests:**
  - `web/tests/unit/data.test.ts` "refuse unsafe profile URL";
  - `web/tests/bff/hardening.test.ts` "gives every page a fresh nonce and no inline-script
    allowance";
  - the browser check described in `docs/operations.md` § CSP.

### 6. Open redirects
- **Surface:** `/login?next=…` and the proxy's redirect to the login page.
- **Protection:**
  - **`next`:** parsed with the WHATWG URL parser and kept only if it stays on the same origin.
    *Phase 7 fixed a bypass:* the old prefix check let `/<TAB>/evil.test` through, and browsers
    resolve that to `https://evil.test/`.
  - **Login redirect:** built from `UI_PUBLIC_ORIGIN`, never from the Host header.
  - **Upstream calls:** the BFF refuses upstream redirects (`redirect: "error"`).
- **Remaining weakness:** none known.
- **Mitigation:** route every new redirect through `safeNextPath`.
- **Tests:**
  - `web/tests/unit/data.test.ts` "post-login redirect (open redirect)";
  - `web/tests/bff/hardening.test.ts` "redirects without a session to the configured public
    origin".

### 7. Host-header poisoning
- **Surface:** the `Host` header on dashboard requests.
- **Protection:**
  - **Caddy:** serves only `DASHBOARD_DOMAIN`; other hosts get no app response.
  - **Dashboard:** `proxy.ts` answers 421 unless the host is `UI_PUBLIC_ORIGIN`'s host or a
    loopback name.
  - **Absolute URLs and CSRF:** absolute URLs come from configuration, and the CSRF origin check
    doesn't trust Host when `UI_PUBLIC_ORIGIN` is set.
- **Remaining weakness:** loopback names are always accepted, so container health checks keep
  working. That only matters for someone who can already reach the container directly.
- **Mitigation:** never publish the dashboard port.
- **Tests:**
  - `web/tests/bff/hardening.test.ts` "refuses Host … with 421" and "accepts the public origin's
    host and loopback hosts";
  - `web/tests/bff/routes.test.ts` "refuses host evil.test:3100 … (DNS rebinding)".

### 8. Forwarded-header spoofing
- **Surface:** `X-Forwarded-For`, `Forwarded`, `X-Real-IP`, `X-Forwarded-Host` and
  `X-Forwarded-Proto` sent by clients.
- **Protection:**
  - **Caddy (no `trusted_proxies`):** replaces any client-sent `X-Forwarded-*` header.
  - **Dashboard:** reads only the entry `UI_TRUSTED_PROXY_HOPS` from the right, and ignores the
    header when set to 0. Next.js passes client-sent `X-Forwarded-For` through unchanged.
  - **API:** runs with `--no-proxy-headers` and keys limits on the TCP peer only.
  - **Never used for decisions:** `X-Forwarded-Host` and `X-Forwarded-Proto`.
  - **Verified on the real stack:** six logins with forged `X-Forwarded-For` values were all
    counted against the real peer.
- **Remaining weakness:** correct only if the dashboard is reachable *solely* through the
  configured number of proxies.
- **Mitigation:** keep the dashboard port unpublished, and set `UI_TRUSTED_PROXY_HOPS` to the
  exact proxy count.
- **Tests:**
  - `web/tests/bff/hardening.test.ts` "forwarded-header trust" (5 cases);
  - `tests/test_api_ops.py::test_forwarded_headers_never_change_the_client_address` and
    `test_other_peers_keep_their_own_budget`.

### 9. Server-side request forgery (SSRF)
- **Surface:** dataset URL templates, redirects followed during checks, and the BFF's upstream
  calls.
- **Protection:**
  - **URLs:** https only, port 443, host allowlist built from the dataset, per-site redirect host
    scope, no IP literals, no credentials.
  - **Addresses:** every resolved address must be globally routable, with IPv4 embedded in IPv6
    unwrapped. The connection goes to that exact validated IP, and SNI override is refused.
  - **BFF:** calls one configured origin with fixed paths and validated IDs.
  - **Phase 7 fix:** `fec0::/10` (deprecated IPv6 site-local) was classified *global* and is now
    refused.
- **Remaining weakness:**
  - A Location header that httpx can't parse makes `fetch()` raise instead of returning
    "redirect rejected". It fails closed (nothing is contacted) and was left unchanged, as an
    engine change without a security need.
  - Addresses inside your own *global* address space aren't distinguished from the internet.
- **Mitigation:** run the API on an egress network that can't reach internal services (in
  `deploy/compose.yaml`, the API shares only `internal` with the dashboard), and add firewall
  egress rules for global ranges you own.
- **Tests:**
  - `tests/test_url_policy.py::test_classify_address` (now includes `fec0::1` and other IPv6
    edge cases);
  - `tests/test_transport.py` redirect, private-IP and `test_unparseable_redirect_fails_closed`
    tests;
  - `web/tests/bff/routes.test.ts` "job id … never reaches the API".

### 10. DNS rebinding
- **Surface:** check hostnames whose DNS answers change between validation and connection; the
  dashboard reached through an attacker's hostname.
- **Protection:**
  - **Checks:** resolution and validation happen inside the connection backend for every
    connection, and the socket connects to the validated IP.
  - **Dashboard:** Host validation (421) plus the CSRF origin/host rules.
- **Remaining weakness:** none known.
- **Mitigation:** none needed beyond keeping `PinnedBackend` in the loop (see § transport review
  in `docs/operations.md`).
- **Tests:**
  - `tests/test_transport.py::test_dns_rebinding_cannot_redirect_a_connection`;
  - `tests/test_url_policy.py::test_dns_rebinding_each_connection_validates_its_own_answer`;
  - `web/tests/bff/routes.test.ts` "DNS rebinding: attacker's name pointing at 127.0.0.1".

### 11. Malicious dataset entries
- **Surface:** `sites.json`. Its URL templates define what the API contacts, and its regexes and
  strings are evaluated against responses.
- **Protection:**
  - **Validation:** JSON Schema plus model validation, with duplicate keys refused.
  - **Policy:** non-https or invalid templates are excluded, and the host allowlist is derived
    from the templates.
  - **Pinning:** `USERNAME_INTEL_DATASET_SHA256` pins the checksum.
  - **Packaging:** the dataset is copied into the image read-only.
  - **Regexes (Phase 8):** `charset` patterns must stay in a backtracking-bounded subset (no
    groups, alternation, backreferences or lookarounds; at most 3 variable quantifiers; 200
    characters), and matched input is capped at 256 characters. Before this, `^(a+)+$` took 2 s
    at 26 characters and doubled with each character.
  - **Literal matching:** soft-404 phrases from the dataset are always escaped.
  - **Size:** the file is capped at 32 MiB, and absurd nesting is refused.
  - **Audit:** `username-intel dataset audit` reports errors, security exclusions and quality
    warnings without changing the file.
- **Remaining weakness:**
  - Whoever controls the dataset decides which public hosts the API contacts.
  - The regex subset bounds cost but doesn't prove a pattern correct.
- **Mitigation:** review dataset changes like code, run `dataset audit` in review, and pin the
  checksum in `api.env`.
- **Tests:**
  - `tests/test_dataset.py::test_schema_rejects_structural_violations` and
    `test_duplicate_json_keys_rejected`;
  - `tests/test_registry.py::test_disabled_and_policy_invalid_sites_are_excluded` and
    `test_default_policy_allows_only_dataset_hosts`;
  - `tests/test_regex_safety.py` (catastrophic patterns rejected, worst allowed patterns timed at
    the cap) and `tests/test_quality.py::test_audit_separates_severities_and_never_modifies_the_file`.

### 12. Resource exhaustion
- **Surface:** request bodies, scans, SSE streams, exports, logs and memory.
- **Protection:** the limits listed in `docs/operations.md` § limits:
  - **Request bodies:** the API caps them at 16 KiB, the dashboard at 16 KiB (4 KiB for login,
    declared or streamed), and Caddy at 64 KB.
  - **API:** per-principal and per-address rate limits, plus active-job, SSE, page-size and
    export caps.
  - **BFF response caps:** 1 MiB for JSON, 6 MiB for exports, 32 MiB per SSE connection.
  - **Audit volume:** throttled audit events.
  - **Containers:** memory and PID limits, and Docker log rotation.
- **Remaining weakness:**
  - All limiters are per process and in memory.
  - Python regex cost is bounded by the dataset subset and input cap (Phase 8), not by a
    timer. Response JSON deeper than 64 levels is not parsed. Node JSON parsing of BFF bodies
    is bounded only by the 16 KiB body cap.
  - Slowloris-style connections are left to Caddy's and uvicorn's defaults.
- **Mitigation:** run only behind Caddy, and keep the container memory limits.
- **Tests:**
  - `tests/test_api.py::test_request_body_size_limit`, `test_export_size_limit`,
    `test_sse_connection_limit_per_owner`, `test_active_job_limit_per_owner` and
    `test_global_active_job_limit`;
  - `web/tests/bff/hardening.test.ts` "request bodies" (3 cases).

### 13. Job enumeration
- **Surface:** job IDs in URLs.
- **Protection:**
  - **IDs:** 128-bit random hex.
  - **API:** another owner's job, an unknown ID and a malformed ID all give the same 404.
  - **BFF:** validates the ID format before any upstream call.
- **Remaining weakness:** within one principal (the dashboard), every session sees every job, by
  design.
- **Mitigation:** none needed (single operator).
- **Tests:**
  - `tests/test_api.py::test_unknown_and_malformed_ids_look_identical` and
    `test_path_traversal_ids_get_a_plain_404`;
  - `web/tests/bff/routes.test.ts` "job id … never reaches the API".

### 14. Cross-owner data access
- **Surface:** API job, result, export and event endpoints with several principals.
- **Protection:**
  - **API:** every query is scoped by owner, including SSE and exports.
  - **Status endpoint:** `/api/v1/status` is limited to `USERNAME_INTEL_OPERATOR_PRINCIPALS` and
    returns only global counts.
- **Remaining weakness:** the dashboard is one principal, so it can't separate operators.
- **Mitigation:** give separate deployments separate keys.
- **Tests:**
  - `tests/test_api.py::test_other_owners_cannot_see_or_touch_a_job` and
    `test_sse_events_belong_to_one_owner_and_job`;
  - `tests/test_storage.py::test_owner_isolation`;
  - `tests/test_api_persistence.py::test_owner_isolation_holds_after_restart`;
  - `tests/test_api_ops.py::test_status_is_for_operator_keys_only`.

### 15. SQLite corruption
- **Surface:** the database file: host crashes, disk errors, manual edits.
- **Protection:**
  - **Startup:** WAL mode with `synchronous=NORMAL` and a `quick_check` when the API starts; a
    corrupt file stops startup.
  - **Checks:** `db check` runs a full `integrity_check` plus `foreign_key_check`.
  - **Backups:** WAL-consistent online backups (`db backup`), restores that verify the backup
    first, and automatic verified backups before migrations.
- **Remaining weakness:** `synchronous=NORMAL` can lose the last transactions on power loss (not
  corruption). Backups are only as recent as the last run.
- **Phase 9:** `deploy/backup.sh` writes age-encrypted, verified backups off the volume, and
  `deploy/restore.sh --rehearse` restores into a separate location (verified in
  `deploy/tests/integration.sh`). Recovery procedure: `docs/operations.md`.
- **Mitigation:** schedule backups (`docs/operations.md` § backups) and test restores.
- **Tests:**
  - `tests/test_storage.py::test_corrupt_files_are_detected`;
  - `tests/test_backup.py::test_corrupt_backup_is_refused_and_target_kept`,
    `test_backup_while_writing_then_restore_elsewhere` and
    `test_migration_keeps_a_verified_backup`.

### 16. Disk exhaustion
- **Surface:** the database, backups and logs.
- **Protection:**
  - **Refusal:** new scans are refused (507) above `max_database_bytes`. `SQLITE_FULL` is
    recognised as `DiskFullError`: the write rolls back, the API answers 507 and refuses new jobs
    until maintenance finds space.
  - **Retention:** cleanup removes old finished jobs.
  - **Logs:** Docker rotates them (10 MB × 5 per container).
  - **Visibility:** `/api/v1/status` reports size, WAL and the storage error count.
- **Remaining weakness:** backups written to the same volume use the same disk.
- **Mitigation:** copy backups off the host, and alert on disk usage.
- **Tests:**
  - `tests/test_backup.py::test_disk_full_is_reported_as_such_and_rolled_back` and
    `test_api_answers_507_when_the_disk_is_full`;
  - `tests/test_api_persistence.py::test_storage_limit_refuses_new_jobs`.

### 17. Log injection
- **Surface:** untrusted text that reaches logs: URL paths, client-provided values.
- **Protection:**
  - **API:** writes JSON lines (every control character escaped) or text with control characters
    escaped.
  - **Dashboard:** writes JSON lines with control and line-separator characters escaped.
  - **Request IDs:** taken from callers only if they match `[A-Za-z0-9._-]{8,64}`.
  - **Throttling:** auth failures, rate limits and CSRF rejections are throttled, so an attacker
    can't flood the log.
- **Remaining weakness:** none known.
- **Mitigation:** log through `audit()` / `clean()` only.
- **Tests:**
  - `tests/test_api_ops.py::test_untrusted_text_cannot_forge_log_lines`, `test_request_ids` and
    `test_rate_limit_and_auth_failure_events_are_throttled`;
  - `web/tests/bff/hardening.test.ts` "escapes control and line-separator characters".

### 18. Secret leakage
- **Surface:** logs, images, client bundles, API and BFF responses, and git.
- **Protection:**
  - **Bundles:** secrets come only from server-side environment variables and are never
    `NEXT_PUBLIC_*`; the bundle scan (`npm run check:secrets`) finds 0 hits.
  - **Logs:**
    - tokens are kept only as SHA-256 digests and never logged;
    - uvicorn's access log, which carries query strings, is disabled;
    - aiosqlite, httpx and httpcore loggers are held at WARNING (aiosqlite logs SQL parameters
      at DEBUG).
  - **Images and git:** images contain no env files or secrets (checked in CI), and env files are
    git-ignored.
- **Remaining weakness:**
  - Environment variables are visible to anyone who can run `docker inspect` on the host.
  - gitleaks covers known secret formats; a custom secret format could slip past it.
- **Mitigation:** restrict Docker access on the host, keep `deploy/*.env` at mode 600, and move to
  Docker secrets or a vault if more people get host access.
- **Phase 9:** gitleaks (pinned by digest) scans the git history and the working tree, locally
  (clean on 2026-11-30) and in CI on every push.
- **Tests:**
  - `tests/test_api.py::test_tokens_never_reach_the_logs`;
  - `tests/test_api_ops.py::test_logs_hold_no_usernames_queries_or_tokens` and
    `test_configured_logging_silences_query_string_access_logs`;
  - `web/tests/bff/hardening.test.ts` "records login failures and successes without secrets";
  - `npm run check:secrets`;
  - CI job `images`.

### 19. Dependency compromise
- **Surface:** PyPI and npm packages, base images, CI actions.
- **Protection:**
  - **Lockfiles:** `uv.lock` and `package-lock.json`, installed `--frozen` / `npm ci`.
  - **Audits:** pip-audit and npm audit run in CI (no known vulnerabilities on 2026-11-29).
  - **Updates:** dependabot proposes grouped weekly updates, and httpx/httpcore are never bumped
    automatically.
  - **Images:** minimal (`python:3.12-slim`, `node:22-bookworm-slim`), and containers run as
    non-root.
- **Remaining weakness:**
  - Lockfiles pin versions and hashes, but a compromised release published *before* locking
    would be trusted.
  - Pins must be kept current, or security fixes stop arriving.
- **Mitigation:** review the diffs of dependency updates, and merge digest and SHA bump PRs
  promptly.
- **Phase 9:** every base image is pinned by digest, and every action by full commit SHA.
- **Phase 10:**
  - `deploy/tests/check-pins.sh` enforces those pins in CI;
  - Dependabot also watches the Caddy pin (`docker-compose`) and the test Dockerfiles;
  - `.gitattributes` keeps shell scripts LF in Windows checkouts. A CRLF `backup.sh` fails
    under `sh` on Linux.
- **Tests:** CI job `audit`; `uv lock --check` / `npm ci` fail on lockfile drift; CI job
  `secrets` (pin check).

## Phase 10 changes to the attack surface

- **Response processing:** a malformed or truncated JSON body can no longer produce `found`
  (integrity stage before any verdict; `tests/test_detection_phase10.py`). This removes a way for
  a site, or anything able to truncate its responses, to fabricate positive answers.
- **New endpoint `GET /api/v1/datasets/readiness`:**
  - bearer-authenticated like `/sites`;
  - returns dataset metadata and counts, never searched usernames;
  - computed once from the file the API loaded, under the API's own URL policy;
  - refuses (503) if the file on disk no longer matches.
  - The dashboard reads it server-side; there is no new BFF route.
- **Live evaluation guard rails:**
  - an attributable written-authorization record with validity dates is required, and every
    host must be in an approved list;
  - the run stops on access denial (HTTP 401/403/407/429 of any kind), unexpected redirects or
    repeated server errors;
  - the report records the authorization reference, never the authorizer's name or usernames.
- **Optional `USERNAME_INTEL_LIVE_REPORT`:**
  - read once, from the API's data volume;
  - a report for another dataset checksum, or a synthetic one, is ignored;
  - it can only change the readiness status shown, never which sites are scanned.
