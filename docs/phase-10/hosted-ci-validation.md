# Phase 10F: hosted CI validation

- **Readers:** the release reviewer.
- **Rule:** a local run never satisfies this gate; only a completed run on GitHub Actions, for
  the release candidate commit, with every job green, does.

## 1. The workflow (`.github/workflows/ci.yml`)

| Job | What it runs |
|---|---|
| `python` | `uv sync --frozen`; ruff; format check; strict mypy; pytest ×3 (API, storage migrations, security regressions, regex safety; all local); original and holdout benchmarks (holdout fails on any new or changed disagreement); `dataset audit`; `dataset readiness`; uploads the benchmark reports as the `quality-reports` artifact |
| `web` | `npm ci`; typecheck; ESLint; unit, component and BFF tests; production build with sentinel secrets plus bundle secret scan |
| `secrets` | gitleaks over the full history and the working tree (pinned digest); `deploy/tests/check-pins.sh` (every image by digest, every action by SHA) |
| `audit` | `pip-audit --strict` on the locked Python set; `npm audit --audit-level=moderate` |
| `images` | builds both production images (no secrets available) and checks that no env file is inside |
| `integration` | `deploy/tests/integration.sh`: Compose validation by `up --wait`, the full stack behind Caddy, exposure, headers, login, SSE through Caddy, dashboard SIGTERM drain and `Last-Event-ID` reconnect, API shutdown, encrypted backup and restore rehearsal |

**CI security:**
- `permissions: contents: read` only;
- every action is pinned to a commit SHA, and the pins are checked by the `secrets` job;
- no repository secrets are used, so nothing can leak to pull requests (the integration test
  generates throwaway secrets);
- no job contacts a site in the dataset: benchmarks replay fixtures, and tests use local mock
  servers;
- every job has a `timeout-minutes`;
- `concurrency` cancels superseded runs on the same ref.

**Triggers:**
- `push` to `main` and `release/**`;
- `pull_request`.

## 2. Hosting status before Phase 10 (verified 2026-11-30)

- **Repository:** public GitHub `slemfisk/UsernameIntelligence`; the active `gh` account has
  admin rights.
- **Earlier runs:** seven `pull_request` runs (Dependabot PRs #1–#7, 2026-11-29), all failed in
  2–4 s. No job started; GitHub's annotation: *"The job was not started because your account is
  locked due to a billing issue."* Example run: 46273115309.
- **Branch protection on `main`:** none. "Require SHA pinning" is off.

## 3. Phase 10 hosted run

Pushing was within the assignment's authorization (repository access and permissions were
available).
- **Branch:** `release/phase-10` (not `main`; nothing was merged and no pull request opened).
- **Push:** triggers `ci` on `push`.

Results: see §4. They are filled in from the GitHub API after the run; nothing is assumed.

## 4. Results

Recorded from the GitHub API (`gh run view 46432968788`):

| Field | Value |
|---|---|
| Workflow run ID | **46432968788** (`https://github.com/slemfisk/UsernameIntelligence/actions/runs/46432968788`) |
| Commit | `5cf4403ed161a968b4ddcf272b4f92fbcf16ab52` (the release candidate) |
| Branch | `release/phase-10` |
| Trigger | `push` |
| Created | 2026-11-30T13:53:13Z |
| `python`, `web`, `secrets`, `audit` | **failure** after 2 s; **0 steps executed** |
| `images`, `integration` | skipped (they depend on `python` and `web`) |
| GitHub annotation on every started job | *"The job was not started because your account is locked due to a billing issue."* |
| Artifacts | none (no step ran) |
| **Final status** | **failure: no job executed. This is not a test result.** |

**Conclusion:** the workflow is configured and was triggered on the real repository, but the
hosting account cannot run jobs. This says nothing about whether the code passes in CI, so the
hosted-CI gate stays **open**. Pushing this documentation commit triggers another run, which will
be refused the same way until the account owner resolves the billing lock (§5). The local
equivalent of every job passed (`docs/release-readiness.md` §15), but a local run does not
satisfy this gate.

## 5. Remaining actions for the repository owner

1. **Billing:** if §4 shows jobs not started, resolve the billing lock on the GitHub account
   (Settings → Billing). Public repositories normally get Actions minutes, so the lock is an
   account state, not a cost of this workflow.
2. **Re-run:** `gh run rerun <run id>`, or push again.
3. **Protect `main`:** require the `python`, `web`, `secrets`, `audit`, `images` and
   `integration` checks and forbid force-pushes.
4. **Actions settings:** enable "require actions to be pinned to a full-length commit SHA".
5. **Dependabot:** close or rebase PRs #1–#7 (major-version bumps made against the old
   workflow) once the release branch is merged.
