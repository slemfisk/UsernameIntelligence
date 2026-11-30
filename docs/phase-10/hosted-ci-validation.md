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

## 5. After the billing lock was cleared (2026-11-30)

The account owner cleared the lock. All results below are from the GitHub API.

| Run | Commit | Result | What it showed |
|---|---|---|---|
| 46432968788, attempt 2 | `5cf4403` | `python`, `web`, `secrets`, `audit` passed; **`images`, `integration` failed** | `"/app/public": not found`. `deploy/web.Dockerfile` copied `web/public`, which existed only as an empty local folder; git does not track empty folders, so a clean checkout lacks it. Local builds used the working tree, so they could not show this. |
| 46451314275 | `4392100` (fix: drop that COPY; `tests/test_dockerfiles.py` requires every copied path to be tracked or generated) | `images` passed; **`integration` failed** | "the resumed stream did not reach completion" |
| 46452097112 | `8fa1949` (the failing check now prints event names and the job state) | **`integration` failed** | resumed stream: 16 `progress`, then `job_cancelled` (id 19); job state `cancelled`. No cancel was requested, and the API log held only a fresh startup line: on the runner, `compose up -d web` had also recreated the `api` dependency, and a stopping API records running scans as `cancelled`. |
| **46453201836** | **`d75f9e1`** (fix: `up -d --no-deps web`, plus an assertion that the API container's id and start time are unchanged; `docs/operations.md` rotation steps corrected) | **success: all 6 jobs** | see §6 |

## 6. Passing run

| Field | Value |
|---|---|
| Workflow run ID | **46453201836** (`https://github.com/slemfisk/UsernameIntelligence/actions/runs/46453201836`) |
| Commit | `d75f9e159be83409616a662edbd027215cf431a9` (the release candidate) |
| Branch / trigger | `release/phase-10` / `push` |
| Time | 2026-11-30T15:41:22Z to 15:44:38Z |
| Runner image | `ubuntu-24.04` |
| `python` | success: ruff, format, mypy; pytest ×3: 845 passed each; original benchmark 59/59 (digest `147cb6d0…a4cd`); holdout 117/118 (digest `b12dbd64…e69e`); dataset readiness 1 unverified, 0 verified |
| `web` | success: typecheck, lint, 204 tests, build, no secrets in 2,019 build files, npm audit 0 |
| `secrets` | success: gitleaks found no leaks (13 commits; working tree); all images and actions pinned |
| `audit` | success: pip-audit no known vulnerabilities; npm audit 0 |
| `images` | success: both images built; no env files inside |
| `integration` | success: 11/11 (dashboard drained in 6 s; resumed after event 2 and completed; API exit 0, scan `cancelled`; encrypted backup; restore rehearsal, 2 jobs) |
| Artifacts | `quality-reports` (20,514 bytes) |
| **Final status** | **success. The hosted-CI gate is met for `d75f9e1`.** |

Evidence extract: `docs/evidence/phase-10-hosted-ci.txt`.

## 7. Remaining actions for the repository owner

1. **Protect `main`:** require the `python`, `web`, `secrets`, `audit`, `images` and
   `integration` checks and forbid force-pushes.
2. **Actions settings:** enable "require actions to be pinned to a full-length commit SHA".
3. **Dependabot:** close or rebase PRs #1–#7 (major-version bumps made against the old
   workflow) once the release branch is merged.
