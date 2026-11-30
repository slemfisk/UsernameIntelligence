# Phase 10H: operational readiness

- **Readers:** the operator and the release reviewer.
- **Evidence date:** 2026-11-30, local machine (Windows 11, Docker Desktop 29.9.3, WSL2 Linux
  kernel 6.18).

## 1. Git

| Item | Result |
|---|---|
| Uncommitted changes reviewed | yes: all Phase 7–10 changes were reviewed file by file (`repository-audit.md` §1) and are intentional; no generated or runtime file is included |
| `.gitignore` | covers databases, WAL/SHM, backups, env files, venv, build output and browser-test output; verified with `git check-ignore` |
| `.gitattributes` (new) | forces LF for shell scripts, Dockerfiles, Caddyfile, YAML and env templates. Before it, a Windows checkout turned `deploy/backup.sh` into CRLF, which `dash` refuses (`set: Illegal option -`); found by running the test suite on Linux. |
| Secret scan: history | gitleaks (pinned digest), `git` mode: 1 commit, **no leaks** |
| Secret scan: working tree | gitleaks `dir` mode over the 216 files git would commit (tracked plus untracked, not ignored): **no leaks** |
| Secret scan: whole folder, ignored output included | 15 hits, all in git-ignored output: 13 are the preview and server-action keys Next.js generates on every build (`web/.next`), 2 are in a `cryptography` type stub (`.venv`). Never committed; `.dockerignore` keeps `.next` out of image builds. |
| Release commit | `d75f9e159be83409616a662edbd027215cf431a9` on branch `release/phase-10` (supersedes `5cf4403` with two fixes found by hosted CI). History was not rewritten. |

## 2. Encrypted backups

| Requirement | Status | Evidence |
|---|---|---|
| Encrypted (age, public key on the host) | **done** | integration test: ciphertext starts with the age header |
| No plaintext on the host disk | **done** | streamed from the container into `age`; the in-volume copy is deleted (integration test, `tests/test_backup.py`) |
| Integrity verification | **done** | `db check` before encrypting; `.sha256` of the ciphertext; `restore.sh` verifies both |
| Restore into a separate location | **done** | `restore.sh --rehearse` (integration test: integrity ok, job counts match) |
| Retention | **done (host side)** | `BACKUP_KEEP=N` (`tests/test_backup.py`); off-host retention is the destination's lifecycle rules |
| Failure alerting | **procedure done** | non-zero exit on any failure (tested); systemd `OnFailure=` example and the `last_backup` alert in `docs/operations.md` |
| RPO / RTO documented | **done** | RPO = backup interval (daily → ≤ 24 h); RTO = minutes for small databases (`docs/operations.md`) |
| Private key offline | **operator action** | the procedure says to generate and keep `identity.txt` offline. Not verifiable from here. |
| **Off-host destination and schedule** | **PENDING** | no destination, credential or schedule exists. Off-host backups are **not active**. |

**Steps to make it active** (operator):
1. Generate the age identity offline and put only the recipient on the host.
2. Choose a destination (object storage bucket or remote host) with a write-only credential and
   lifecycle rules (e.g. 7 daily, 4 weekly).
3. Install the systemd service and timer from `docs/operations.md`, with `BACKUP_KEEP` and the
   `rclone copy` step.
4. Point the `OnFailure=` unit at your alerting, and alert on `last_backup` older than the RPO.
5. Run the timer once, then `restore.sh --rehearse` on the shipped file; record the date.

## 3. Docker and host security

| Check | Result | How verified |
|---|---|---|
| Docker group / socket | **root-equivalent**: documented; restrict it to the operator; never mount the socket; no TCP API | `docs/operations.md` § Docker daemon access (host policy, not verifiable from the repository) |
| Container privileges | all services `read_only`, `cap_drop: [ALL]`, `no-new-privileges`, PID and memory limits; only Caddy adds `NET_BIND_SERVICE`; images run as non-root (`app`, `node`) | `deploy/compose.yaml`, Dockerfiles |
| Mounted volumes | API: `/data` (named volume) + tmpfs `/tmp`; Caddy: `Caddyfile` read-only + data/config volumes; dashboard: tmpfs only. No host paths besides the Caddyfile, no Docker socket. | `deploy/compose.yaml` |
| Host networking | none (no `network_mode: host`) | `deploy/compose.yaml` |
| Public ports | only Caddy (80, 443) | integration test: `docker ps` shows host bindings only for the proxy |
| Internal network isolation | `internal` network is `internal: true` (no route out); the dashboard has no egress network | compose + integration test (the stack works with the dashboard on internal + edge only) |
| Egress restrictions | **application level only**: https/443, allowlisted hosts, global addresses (URL policy, tested). No network-level filter is configured. | finding DEP-5; `DOCKER-USER` rules in `docs/operations.md` |

## 4. Shutdown and recovery: full-stack results

`bash deploy/tests/integration.sh` (real images built from pinned digests, Caddy in front;
the test-only API image scans only local mock sites):

| Check | Run 1 (13:26 UTC) |
|---|---|
| api, web and proxy healthy (startup order via health checks) | ok |
| only Caddy publishes ports | ok |
| HSTS and nonce-based CSP | ok |
| login through Caddy | ok |
| SSE progress through Caddy and the BFF relay | ok |
| dashboard SIGTERM: drained in 7 s, ended the open stream cleanly | ok |
| the scan kept running in the API | ok |
| browser reconnect with `Last-Event-ID`: resumed after event 3, reached completion | ok |
| API shutdown mid-scan: exit 0, running scan recorded as `cancelled` | ok |
| backup during normal operation: encrypted, integrity-checked, no plaintext left | ok |
| restore rehearsal into a separate path: integrity ok, 2 jobs | ok |

**Hosted:** run 46453201836 on `d75f9e1`, 11/11 on `ubuntu-24.04`. Its first hosted attempts found
that `compose up -d web` can also recreate the API, which cancels running scans. The script
and the operator's rotation steps now use `--no-deps`, and the test asserts that the API
container is untouched (`hosted-ci-validation.md` §5).

Run 2 (13:50 UTC, on the first candidate tree): 11/11 again. The dashboard drained in 8 s and the reconnect resumed after event 6 (`docs/evidence/phase-10-final-matrix.txt`). The 15 s stop grace period still leaves margin.

**Covered by automated tests rather than this script:**
- **Interrupted job handling:** jobs unfinished at startup become `interrupted` (`tests/test_api_persistence.py`).
- **SQLite consistency:** quick check at start, `db check`, migrations with a verified backup
  (`tests/test_storage.py`, `tests/test_backup.py`).
- **Database corruption recovery:** a corrupted file is detected (`DatabaseCorruptError`),
  never silently used, and restored from a verified backup (`tests/test_backup.py`; procedure in
  `docs/operations.md` § Recovering from database corruption).

## 5. Status

| Area | Status |
|---|---|
| Git hygiene and secret scanning | done |
| Encrypted backup tooling, verification, rehearsal | done |
| Off-host backups active | **PENDING** (operator: destination, credential, schedule) |
| Docker review | done; network egress filter **recommended**, not configured (DEP-5) |
| Shutdown and recovery | verified locally and on GitHub Actions (run 46453201836, 11/11) |
