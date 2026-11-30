# Phase 10A: repository audit

- **Date:** 2026-11-30, before any Phase 10 change. Every statement was re-verified against the
  repository and the hosting platform, not taken from the Phase 9 report.
- **Auditor:** the developer (internal review, not independent).
- **Readers:** the release reviewer.

## 1. Verified repository state

| Item | Verified value |
|---|---|
| Branches | `main` (local) and `origin/main`, both at `a8fcd0b` ("Here", 2026-11-29); no other branches or tags |
| Remote | `origin` → `github.com/slemfisk/UsernameIntelligence`, **public**. The active `gh` account has admin rights. |
| Uncommitted work at audit start | 50 paths: 34 modified, 16 untracked entries (Phases 7–9: evaluation package, holdout, readiness, shutdown, backup scripts, integration test, docs) |
| Tracked files | 181. None is a database, WAL, backup, `.env`, key or certificate. |
| `.gitignore` | Covers `.venv`, caches, `var/`, `*.db`, `*.db-wal`, `*.db-shm`, `*.bak`, backup metadata, `deploy/*.env`, `.env*` (templates excepted) and Playwright output. `web/.gitignore` covers `node_modules`, `.next`, `.env*`. |
| Branch protection on `main` | **None** (GitHub API: "Branch not protected") |
| Actions settings | enabled; all actions allowed; "require SHA pinning" **off** |

**Corrections to the Phase 9 report:**
1. *"The repository has no remote and no CI run history"* (ENG-1 evidence) is **wrong**: a public
   GitHub remote exists.
2. Hosted CI **was triggered** seven times on 2026-11-29: the `pull_request` runs for Dependabot
   PRs #1–#7. **No job ever ran.** GitHub's annotation on every job reads: *"The job was not
   started because your account is locked due to a billing issue."* Those runs also used the
   *committed* workflow (Phase 6), not the Phase 9 one. Dependabot's own update jobs did complete
   at 22:12 UTC the same day.

## 2. Architecture (unchanged; summary)

Python package `username_intel`:
- `engine`: URL policy, pinned DNS transport, scheduler, detection, confidence;
- `scan`: jobs and registry;
- `storage`: SQLite, migrations, backup;
- `api`: FastAPI REST + SSE;
- `evaluation`: corpora, metrics, readiness, live workflow.

The rest of the stack:
- **CLI:** `username-intel`.
- **Dashboard:** Next.js 16 BFF (`web/`), server-side sessions and CSRF, fixed upstream paths.
- **Deployment:** Docker Compose behind Caddy (`deploy/`).
- **Topology:** one API process per database file.

Full description: `docs/security-review.md`.

## 3. Security-sensitive components

| Component | Files | Regression tests present |
|---|---|---|
| URL policy, DNS pinning, redirects | `engine/url_policy.py`, `engine/transport.py` | `test_url_policy.py`, `test_transport.py` |
| Response processing | `engine/detection.py`, `engine/soft404.py`, `engine/blocking.py` | `test_detection*.py`, `test_blocking.py` |
| Dataset parsing, regex | `dataset.py`, `models.py`, `regex_safety.py` | `test_dataset.py`, `test_models.py`, `test_regex_safety.py` |
| API auth, owner scoping, limits | `api/auth.py`, `api/dependencies.py`, `api/limits.py`, `api/routes/*` | `test_api*.py` |
| Storage, backup, migrations | `storage/*` | `test_storage.py`, `test_backup.py` |
| BFF sessions, CSRF, proxy trust, CSP, upstream | `web/src/lib/server/*`, `web/src/proxy.ts` | `web/tests/bff/*`, `web/tests/unit/security.test.ts` |
| Graceful shutdown, SSE relay | `web/src/lib/server/shutdown.ts`, `event-relay.ts` | `sse-relay.test.ts`, `deploy/tests/integration.sh` |
| Live evaluation guard rails | `evaluation/live.py` | `test_quality.py` |
| Deployment hardening | `deploy/compose.yaml`, Dockerfiles, `Caddyfile` | `deploy/tests/integration.sh` |

Every listed component had tests at audit start.

## 4. Dependencies and supply chain

| Check | Result |
|---|---|
| Python lockfile | `uv.lock`, enforced by `uv sync --frozen` locally, in CI and in the image build |
| Frontend lockfile | `web/package-lock.json`, enforced by `npm ci` |
| httpx / httpcore | `httpx>=0.28,<0.30` (locked 0.29.0) and `httpcore>=1.0.9,<2` (locked 1.0.9); Dependabot ignores both |
| Container images | python, node, caddy, uv and alpine (test-only) are all pinned by `@sha256` digest |
| GitHub Actions | checkout, setup-node and setup-uv are pinned to 40-character commit SHAs (annotated tags peeled) |
| Workflow container | gitleaks is pinned by digest |
| Other locked versions | fastapi 0.165.0, pydantic 2.14.4, uvicorn 0.55.0, aiosqlite 0.22.1, next 16.4.6, react 19.3.1, zod 4.6.7 |
| Dependabot | **Gaps:** the Caddy pin in `compose.yaml` (needs the `docker-compose` ecosystem) and `deploy/tests/*.Dockerfile` were not watched |
| Open Dependabot PRs | #1–#7, all **major** bumps (TypeScript 7, ESLint 10, @types/node 26, Node 26 image, checkout 7, setup-node 7, setup-uv 7) against the old workflow. None merged; none should be without review and a passing hosted CI. |

## 5. Missing evidence (at audit start)

- **Hosted CI:** no job has ever executed on the hosting platform (billing lock). *Later:* the
  lock was cleared, and run 46453201836 passed on the release candidate (`hosted-ci-validation.md`).
- **Live evaluation:** none authorized; no test accounts.
- **External security assessment:** none.
- **Independent detection validation:** both corpora were written by the developer.
- **Off-host backups:** no destination or schedule configured.
- **GitHub repository protection:** no branch protection; SHA pinning not enforced.

## 6. Regressions and defects found

Baseline re-run before changes: Python 782 passed, 1 skipped (Windows). The original benchmark
was 59/59, and the holdout disagreed in exactly the 5 frozen cases. **No regression was found.**

Defects and gaps found by the audit. Each is fixed in Phase 10, with tests, unless marked otherwise.

| # | Finding | Disposition |
|---|---|---|
| A1 | Phase 9 report wrongly stated "no remote / never run" | corrected here and in `docs/release-readiness.md` |
| A2 | Readiness could mark a site `verified` without an explicit ID, declared languages or missing-account tests, and accepted a live report for a different dataset version | fixed (`evaluation/readiness.py`) |
| A3 | Live allowlist needed only a free-text scope: no attributable written authorization, no expiry, no approved-host check, no requirement for both classes | fixed (`evaluation/live.py`) |
| A4 | Live runs stopped only on `blocked`, not on unexpected redirects or repeated server errors | fixed |
| A5 | Dataset format had no field for known-missing accounts (DATA-2) | fixed: optional `missing_test` |
| A6 | CI lacked a pin check, job timeouts, retained artifacts and a release-branch trigger | fixed (`.github/workflows/ci.yml`, `deploy/tests/check-pins.sh`) |
| A7 | Dependabot did not watch the Caddy pin or the test Dockerfiles | fixed (`.github/dependabot.yml`) |
| A8 | Dashboard: no readiness view; confidence not marked heuristic; the Overview said the API exposes no storage statistics, although `/api/v1/status` does | fixed |
| A9 | `backup.sh` had no retention; failure alerting was undocumented | fixed (`BACKUP_KEEP`, systemd example) |
| A10 | `main` is unprotected; "require SHA pinning" off | **open**: repository-owner setting (see `hosted-ci-validation.md`) |
| A11 | Local `gitleaks dir` over the whole folder reports 15 hits, all in git-ignored output: 13 per-build Next.js preview/server-action keys in `web/.next`, and 2 in a `cryptography` type stub in `.venv` | not a leak: neither is committed nor copied into images (`.dockerignore`). The scan of the committable file set is clean (`operational-readiness.md`). |

## 7. Recommended fixes not done here

- Enable branch protection on `main` (require the `ci` checks, no force-push) and turn on
  "require actions to be pinned to a full-length commit SHA" (repository owner).
- Resolve the GitHub billing lock (account owner). *Done 2026-11-30.*
- Close or rebase the seven major-version Dependabot PRs after the release branch lands.
