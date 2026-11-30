# Release readiness report

- **Report version:** RR-2 (Phase 10), superseding RR-1 (Phase 9). **Date:** 2026-11-30.
- **Release candidate:** branch `release/phase-10`, commit `d75f9e159be83409616a662edbd027215cf431a9`.
  It supersedes the first candidate `5cf4403` with two deployment fixes found by hosted CI
  (§11). This report's own updates after that commit are documentation only.
- **Readers:** the operator, the release reviewer, and whoever is authorized to accept risk.

This is the authoritative release-readiness document. It gives no overall percentage or score:
readiness is the set of findings and gates below, each with its evidence.

## 1. Executive summary

**Decision: NO-GO.** The platform is not ready for production. It is not approved for a
restricted internal deployment either, because no authorized owner has accepted the remaining
risks (§20).

**Done and verified in Phase 10:**
- DET-3 (truncated JSON answered `found`) is fixed with regression tests. DET-5 is improved.
  DET-4 was investigated and the behaviour kept, with the evidence hierarchy documented.
- Dataset readiness can no longer be raised without complete metadata and live evidence for the
  exact dataset version. It is visible in the CLI, API and dashboard.
- The live evaluation workflow requires an attributable, dated written authorization and
  approved hosts, and stops on access denial, unexpected redirects and repeated errors.
- The supply-chain pins are enforced in CI.
- Line endings are forced to LF for scripts: a Windows checkout used to break `backup.sh` on
  Linux.
- The full local test matrix passes on Windows and Linux (§15).
- **Hosted CI passed** on the release candidate: run 46453201836, all six jobs green (§11). Its
  first real runs found two deployment defects that local runs could not show; both are
  fixed with regression checks.

**Release gates (the open ones cannot be resolved by more local work):**

| Gate | Status |
|---|---|
| Hosted CI on the real repository | **passed**: run 46453201836 on `d75f9e1`, every job green |
| Authorized live evaluation | **not performed**: no authorization, no test accounts |
| Dataset with real verification evidence | **1 site, 0 verified** |
| Independent security assessment | **not performed** |
| Off-host backups active | **not configured** |

**Kinds of evidence:**

| Kind | Meaning in this report |
|---|---|
| Automated testing | test suites, benchmarks, scanners and the container integration test, run locally on 2026-11-30 (Windows 11 and Linux in Docker) and on GitHub Actions (§11) |
| Internal review | analysis by the developer: the threat model, `docs/phase-10/*`, this report |
| Independent external assessment | **none**: no penetration test, external code review, external detection validation or audit |
| Hosted CI | GitHub Actions run 46453201836 (§11); a local run never counts |

## 2. Current architecture

Unchanged in Phase 10 except for one read-only API endpoint (`GET /api/v1/datasets/readiness`)
and one dashboard page (`/dataset`):
- Caddy (TLS, the only published ports) → Next.js BFF dashboard (operator session, CSRF,
  server-side token) → FastAPI (one uvicorn worker per SQLite file) → the dataset's sites;
- https only, DNS-pinned to global addresses.

Diagram, trust boundaries and endpoint inventory: `docs/security-review.md`. Deployment:
`docs/operations.md`.

## 3. Phase 9 findings and their disposition

| ID | Phase 9 | Now | Disposition |
|---|---|---|---|
| ENG-1 | High: CI never run on a hosting platform | **resolved** | the billing lock was cleared; run 46453201836 passed every job on the release candidate (§11) |
| ENG-2 | Low: uncommitted work | **resolved** | release commit on `release/phase-10` |
| ENG-3 | Info: local gates pass | Info | re-run, §15 |
| DET-1 | High: no live evaluation | **High** | unchanged: needs authorization and accounts |
| DET-2 | Medium: holdout not independent | **Medium** | unchanged, and the holdout is now partly seen (4 cases); procedure in `docs/phase-10/independent-validation.md` |
| DET-3 | Medium: truncated JSON → `found` | **resolved** | integrity stage, 16 regression tests |
| DET-4 | Low: not-found text in a profile only lowers confidence | **Low (accepted behaviour)** | investigated; kept (the case's truth is EXISTS); evidence hierarchy documented |
| DET-5 | Low: "404 \| Site", unaccented fr/pt | **resolved** | title segments, accent-insensitive phrases; 23 tests including traps |
| DET-6 | Info: calibration not justified | Info | unchanged |
| DET-7 | Info: multilingual coverage | Info | unchanged; accent-free variants now pass |
| DATA-1 | High: 1-site, unverified dataset | **High** | unchanged in substance; GitHub gained an explicit ID and a language |
| DATA-2 | Medium: no missing-account field | **resolved** | optional `missing_test` field, schema regenerated |
| DATA-3 | Info | Info | audit clean (1 info) |
| APP-1 | High: no external assessment | **High** | unchanged; package and scope ready |
| APP-2 … APP-5 | Medium / Low / Low / Info | unchanged | — |
| DEP-1 … DEP-4 | Medium / Low / Info / Info | unchanged; DEP-3 now enforced by CI | — |
| OPS-1 … OPS-3 | Medium / Low / Info | unchanged; OPS-3 re-verified | — |
| BAK-1 | Medium: backups not scheduled | **Medium** | retention, alerting procedure and systemd example added; destination still missing |
| BAK-2, BAK-3 | Info | Info | re-verified |

## 4. Phase 10 changes

| Area | Change | Files |
|---|---|---|
| Detection | JSON response-integrity stage (DET-3); title-segment "404" and accent-insensitive phrases (DET-5) | `engine/detection.py`, `engine/soft404.py`, `tests/test_detection_phase10.py` |
| Evaluation | holdout baseline update 1 (labels unchanged); label digests pinned; live report fields (evaluation ID, scope, stop reason) | `evaluation/holdout.py`, `evaluation/benchmark.py`, `evaluation/models.py`, `evaluation/report.py` |
| Live evaluation | written authorization with validity dates, approved hosts, both classes required; stops on 401/403/407/429, redirects, repeated 5xx or transport errors | `evaluation/live.py` |
| Dataset | `missing_test` field; stricter `verified`; readiness report with totals and gaps; judged under the running policy | `models.py`, `evaluation/readiness.py`, `data/sites.json`, `data/schema.json` |
| API | `GET /api/v1/datasets/readiness`; optional `USERNAME_INTEL_LIVE_REPORT` | `api/routes/sites.py`, `api/config.py`, `api/dependencies.py` |
| Dashboard | Dataset page; verified count on Overview; heuristic confidence labels; clearer absence wording; `readiness_unavailable` passes through the BFF | `web/src/app/(dashboard)/dataset/page.tsx`, `results-explorer.tsx`, `live-job.tsx`, `upstream.ts` |
| CI and supply chain | release-branch trigger, concurrency, job timeouts, pin check, readiness step, benchmark artifacts; Dependabot for compose and test Dockerfiles | `.github/workflows/ci.yml`, `.github/dependabot.yml`, `deploy/tests/check-pins.sh` |
| Operations | `BACKUP_KEEP` retention; failure alerting and a systemd example; egress firewall example; `.gitattributes` (LF) | `deploy/backup.sh`, `docs/operations.md`, `.gitattributes` |
| Deployment (found by hosted CI) | the web image no longer copies the untracked, empty `web/public` (a clean checkout lacks it); dashboard-only restarts use `--no-deps`, because some Compose versions also recreate the API, which cancels running scans | `deploy/web.Dockerfile`, `tests/test_dockerfiles.py`, `deploy/tests/integration.sh`, `docs/operations.md` |
| Documentation | the eight `docs/phase-10/*` documents; updated security review, threat model, detection quality, operations, README | `docs/` |

## 5. Detection validation

Both corpora are synthetic and replayed through the real code. Every servable case is also
served over HTTPS through the real transport, with identical verdicts. **Synthetic results
are not real-world accuracy.**

`unknown`, `blocked` and `error` are never counted as negatives. Intervals are 95% Wilson
intervals.

| | Original corpus v1 (development) | Holdout holdout-1, first run (Phase 9, frozen) | Holdout holdout-1, after baseline update 1 |
|---|---|---|---|
| Sites / cases | 16 / 59 | 25 / 118 | 25 / 118 |
| Label digest | `147cb6d0…a4cd` | `b12dbd64…e69e` | `b12dbd64…e69e` (unchanged) |
| TP / FP / TN / FN | 19 / 1 / 19 / 1 | 35 / 1 / 45 / 1 | 35 / 1 / 48 / 1 |
| Precision | 95.0% [76.4–99.1] | 97.2% [85.8–99.5] | 97.2% [85.8–99.5] |
| Recall (decisive) | 95.0% [76.4–99.1] | 97.2% [85.8–99.5] | 97.2% [85.8–99.5] |
| False-positive rate | 5.0% [0.9–23.6] | 2.2% [0.4–11.3] | 2.0% [0.4–10.7] |
| False-negative rate | 5.0% [0.9–23.6] | 2.8% [0.5–14.2] | 2.8% [0.5–14.2] |
| Decisive / unknown / blocked / error | 67.8 / 23.7 / 6.8 / 1.7% | 70.3 / 19.5 / 5.1 / 5.1% | 72.0 / 17.8 / 5.1 / 5.1% |
| Answered as labeled | 59/59 (100%, [93.9–100]) | 113/118 (95.8%) | 117/118 (99.2%, [95.4–99.9]) |

- **The one FP and one FN** in each corpus are deliberate dataset-limit cases (a signature present
  on the not-found page; private profiles that look missing). No rule can fix them.
- **Confidence** is a heuristic evidence strength. Calibration is not statistically justified
  (`docs/detection-quality.md`).
- **The holdout improvement (113 → 117) must not be read as independent evidence:** the four
  resolved cases were seen before the fixes.

## 6. Holdout results and frozen findings

| Case | First run | Now | Finding |
|---|---|---|---|
| `h-jsonv2-truncated` | found | unknown (`response_truncated`) | DET-3, resolved |
| `h-softlike-404-pipe` | unknown | not_found | DET-5, resolved |
| `h-fr-missing-unaccented` | unknown | not_found | DET-5, resolved |
| `h-pt-missing-unaccented` | unknown | not_found | DET-5, resolved |
| `h-dynamic-sidebar-conflict` | found | found | DET-4, behaviour kept; still a known disagreement |

**Frozen baseline:**
- **CI gate:** CI fails on any new disagreement or any change to the open one.
- **Label digests:** `tests/test_quality.py::test_corpus_labels_are_frozen` pins them.
- **First run:** kept verbatim in `docs/evidence/holdout-1-first-run.txt`.
- **After the update:** recorded in `docs/evidence/holdout-1-baseline-update-1.txt`.

## 7. Independent validation status

**PENDING.** Both corpora were written by the developer. The procedure for an independent
reviewer is in `docs/phase-10/independent-validation.md`: blind labeling, frozen labels, a
reproducible run, a disagreement register and an attributed report.

## 8. Dataset readiness

| verified | unverified | needs_work | excluded | rejected |
|---|---|---|---|---|
| 0 | 1 (GitHub) | 0 | 0 | 0 |

GitHub's remaining gaps:
- fewer than 2 `missing_test` accounts;
- no authorized live evaluation.

Rules and report: `docs/phase-10/dataset-readiness.md`. The platform's real-site coverage is a
one-site sample.

## 9. Live evaluation status

**NOT PERFORMED.** No written authorization, approved scope or evaluator-controlled test
accounts exist, and no request was sent to any real site. The protocol, allowlist format, stop
conditions and report fields are in `docs/phase-10/live-evaluation-protocol.md`.

## 10. Security assessment status

- **Automated security tests:** pass (§15). They cover authentication, sessions, CSRF, proxy
  trust, Host validation, open redirects, SSRF and DNS rebinding, body and response limits,
  regex safety, response integrity, log injection and secret leakage.
- **Internal review:** threat model (19 threats plus the Phase 10 changes) and
  `docs/phase-10/repository-audit.md`.
- **Independent external assessment: PENDING.** None has taken place. The package and scope
  are ready (`docs/security-review.md`, `docs/phase-10/external-security-assessment.md`).

## 11. Hosted CI status

**Gate met.** Run **46453201836** on the release candidate:

| Field | Value |
|---|---|
| Commit / branch / trigger | `d75f9e159be83409616a662edbd027215cf431a9` / `release/phase-10` / `push` |
| Time | 2026-11-30T15:41:22Z to 15:44:38Z, runner image `ubuntu-24.04` |
| `python` | lint, format, mypy; pytest ×3: **845 passed** each time; benchmarks 59/59 and 117/118 with the pinned label digests; dataset audit and readiness |
| `web` | typecheck, lint, **204 tests passed**, production build, no secrets in 2,019 build files, npm audit 0 |
| `secrets` | gitleaks: no leaks (13 commits, working tree); all images and actions pinned |
| `audit` | pip-audit: no known vulnerabilities; npm audit: 0 |
| `images` | both production images built, no env files inside |
| `integration` | **11/11** checks on the runner, including the dashboard drain (6 s), `Last-Event-ID` resume, API shutdown and the encrypted backup and restore rehearsal |
| Artifact | `quality-reports` (benchmark reports) |

**How it got there** (all recorded in `docs/phase-10/hosted-ci-validation.md`):
1. **Billing lock:** runs 46432968788 and 46433088337, and seven earlier runs, executed no job.
   The account owner cleared the lock.
2. **Re-run of `5cf4403`** (run 46432968788, attempt 2): `images` and `integration` failed. The
   web image copied `web/public`, which existed only as an empty, untracked local folder. Fixed
   in `4392100` with `tests/test_dockerfiles.py`.
3. **Run 46451314275** (`4392100`): `integration` failed because the resumed stream ended in
   `job_cancelled`. Run 46452097112 (`8fa1949`, diagnostics only) showed that nothing had
   requested a cancel and the API had been recreated. On the runner, `compose up -d web` also
   recreated the `api` dependency, and a stopping API records running scans as cancelled. Fixed
   in `d75f9e1`: `--no-deps`, plus an assertion that a dashboard restart leaves the API
   container untouched. The same command was in the operator's secret-rotation steps, so
   `docs/operations.md` was corrected too.
4. **Run 46453201836** (`d75f9e1`): every job green.

## 12. Supply-chain verification

| Check | Result |
|---|---|
| Base images by digest (python, node, caddy, uv, alpine) | yes: enforced by `check-pins.sh` in CI |
| Actions by commit SHA (checkout, setup-node, setup-uv, upload-artifact) | yes: enforced; annotated tags peeled |
| Lockfiles | `uv.lock` (`--frozen`), `package-lock.json` (`npm ci`) |
| httpx / httpcore | `<0.30` / `<2`; locked 0.29.0 / 1.0.9; never auto-bumped |
| Vulnerability audits | pip-audit and npm audit (§15) |
| Update automation | Dependabot: uv, npm, docker (`/deploy`, `/deploy/tests`), docker-compose, github-actions. Seven major-version PRs are open and unmerged. |
| Repository settings | **gaps:** `main` unprotected; "require SHA pinning" off (ENG-4) |

## 13. Backup and restore evidence

| Item | Evidence |
|---|---|
| WAL-consistent backup, integrity check, age encryption streamed out of the container, no plaintext left | integration test (§15) |
| Ciphertext SHA-256; retention (`BACKUP_KEEP`); non-zero exit on failure | `tests/test_backup.py` (backup script tests with fake compose/age) |
| Restore rehearsal into a separate location, counts match | integration test |
| Corruption detected, corrupt backup refused, target kept | `tests/test_backup.py`, `tests/test_storage.py` |
| RPO / RTO | RPO = backup interval; RTO = minutes for small databases (`docs/operations.md`) |
| **Off-host destination and schedule** | **not configured** (BAK-1) |

## 14. Docker and host security

- **Containers:** read-only, all capabilities dropped (Caddy: `NET_BIND_SERVICE`),
  `no-new-privileges`, non-root, PID and memory limits; no host networking, no Docker socket.
- **Networks:** only Caddy publishes ports (verified); the internal network has no route out.
- **Egress:** application-level only (DEP-5).
- **Docker daemon access:** root-equivalent and secrets visible via `docker inspect` (DEP-1);
  the host policy is documented, but not verifiable from the repository.

Details: `docs/phase-10/operational-readiness.md`.

## 15. Test matrix

The local matrix below ran on 2026-11-30 against the first candidate tree, committed as `5cf4403`.
The final candidate `d75f9e1` differs from it in `deploy/web.Dockerfile`,
`deploy/tests/integration.sh`, `docs/operations.md` and one new test file
(`tests/test_dockerfiles.py`). After those changes, the following ran locally:
- the Python suite (844 passed, 1 skipped, Windows);
- lint and strict mypy;
- the web image build from a tree without `web/public`;
- the full-stack integration test, twice (11/11).

The hosted run then executed the whole CI matrix on `d75f9e1` (§11).

- **Windows:** Windows 11 (10.0.26300), Python 3.12.10, Node 24.19.0.
- **Linux:** Debian `python:3.12-slim` (glibc 2.41) in Docker 29.9.3 on WSL2 kernel 6.18.

| Test category | Command | Result |
|---|---|---|
| Python lint / format / types | `ruff check`, `ruff format --check`, `mypy` (strict, 94 files) | pass (exit 0) |
| Python unit + integration tests, ×3 (Windows) | `uv run pytest -q` | 843 passed, 1 skipped (POSIX permission bits), 3 consecutive runs, exit 0 |
| Python tests (Linux) | same, in `python:3.12-slim` | 844 passed, 0 skipped, exit 0 |
| Original benchmark | `quality benchmark --corpus original` | 59/59, label digest `147cb6d0…a4cd`, exit 0 |
| Holdout benchmark | `quality benchmark --corpus holdout` | 117/118, only the frozen DET-4 case, label digest `b12dbd64…e69e`, exit 0 |
| Frozen-finding regression | `test_holdout_disagreements_are_exactly_the_documented_findings`, `test_corpus_labels_are_frozen` | pass |
| Regex safety, dataset, API, migrations, auth, authorization, SSE (API side) | included in the Python suites (`test_regex_safety.py`, `test_dataset.py`, `test_api*.py`, `test_storage.py`) | pass |
| Dataset audit | `dataset audit --dataset data/sites.json` | 0 errors, 0 security, 0 warnings, 1 info; exit 0 |
| Dataset readiness | `dataset readiness` | 1 unverified, 0 verified; exit 0 |
| Frontend tests ×3 | `vitest run` (unit, components, BFF incl. SSE relay) | 204 passed, 3 consecutive runs |
| TypeScript / ESLint | `npm run typecheck`, `npm run lint` | pass |
| Production build + bundle secret scan | `npm run check:secrets` | no secrets in 2,249 build files |
| Dependency audit | `npm audit --audit-level=moderate`; `pip-audit --strict` (locked set) | 0 vulnerabilities; no known vulnerabilities |
| Pin verification | `sh deploy/tests/check-pins.sh` | all images and actions pinned |
| Secret scanning | gitleaks `git` (history) and `dir` (the 225 committable files) | no leaks in either |
| Docker build | both production images from pinned digests | built; no env files inside; holdout 117/118 inside the API image |
| Full-stack integration | `bash deploy/tests/integration.sh` | 11/11 checks |
| Shutdown and reconnect | (integration) | dashboard drained in 8 s, stream ended cleanly, scan continued, `Last-Event-ID` resumed after event 6; API exit 0, scan recorded `cancelled` |
| Backup integrity / restore rehearsal | (integration) + `tests/test_backup.py` | encrypted, checked, no plaintext left; rehearsal integrity ok, 2 jobs |
| Dashboard walkthrough | production build in a browser against the dev stack | pass; 2 defects found and fixed (`docs/phase-10/dashboard-release-review.md`) |
| Hosted CI | GitHub Actions, `ubuntu-24.04` | run 46453201836: all 6 jobs green; Python 845 passed ×3, frontend 204, integration 11/11 (§11) |
| Authorized live evaluation | — | **pending**: not authorized |
| External security review | — | **pending**: not performed |

**Flaky tests:** none were observed in 6 Python and 3 frontend runs.

**Earlier failure on Linux:** the first Linux run of the new tests failed twice. That was not
flakiness:
- one cause was an incomplete test image;
- the other was CRLF line endings in a Windows checkout of `backup.sh`, a real portability
  defect, fixed with `.gitattributes`.

The full log is kept with the release evidence (`docs/evidence/phase-10-final-matrix.txt`).

## 16. Known limitations

- Detection is validated on synthetic corpora written by the developer only; real-world accuracy
  is unknown.
- Confidence is a heuristic, not a probability.
- A not-found phrase quoted in a real profile's body only lowers confidence (DET-4).
- One operator credential, no MFA, no per-user identity (APP-2).
- In-memory sessions and limiters (APP-4).
- Single instance, no high availability (OPS-1).
- The dataset decides which public hosts are contacted; the bundled dataset has one site.

## 17. Outstanding findings

| ID | Severity | Finding | Evidence | Remediation |
|---|---|---|---|---|
| ENG-4 | Medium | `main` has no branch protection; SHA pinning not enforced by the repository | GitHub API, `repository-audit.md` | require the CI checks, forbid force-push, enable SHA-pinning enforcement |
| DET-1 | High | No authorized live evaluation | §9 | authorization, test accounts, `quality live` |
| DET-2 | Medium | No independent detection validation; holdout partly seen | §7 | independent reviewer and a new corpus |
| DET-4 | Low | Not-found body text on a real profile only lowers confidence | `docs/detection-quality.md` § evidence hierarchy | accepted behaviour; structural `m_string` per site |
| DATA-1 | High | 1-site dataset, 0 verified | §8 | curate the production dataset; live-verify |
| APP-1 | High | No independent security assessment | §10 | commission it with the prepared scope |
| APP-2 | Medium | Shared operator password, no MFA | threat model §1 | SSO/MFA proxy or per-user accounts |
| APP-3 | Low | `style-src 'unsafe-inline'` | operations § CSP | revisit |
| APP-4 | Low | In-memory limiter and sessions | threat model §2 | accept or persist |
| DEP-1 | Medium | Secrets in container environments, visible to Docker-daemon users | operations § host security | restrict Docker access; Docker secrets or a vault |
| DEP-2 | Low | Pins must be kept current | Dependabot configured | merge digest/SHA bumps after green CI |
| DEP-5 | Medium | No network-level egress filter (application policy only) | compose, operations | `DOCKER-USER` rules (example in operations) |
| OPS-1 | Medium | Single instance; restarts cancel scans and end sessions | integration test | accept, or plan maintenance windows |
| OPS-2 | Low | No alerting wired up | operations § monitoring | connect status, readiness and backup age to monitoring |
| BAK-1 | Medium | Off-host backups not configured or scheduled | §13 | destination, credential, systemd timer, alert on failure |

ENG-1 is resolved (hosted run 46453201836, §11). No Critical finding was identified, which does
not mean none exist. Informational items (ENG-3,
DET-6, DET-7, DATA-3, APP-5, DEP-3, DEP-4, OPS-3, BAK-2, BAK-3) are as in §3.

## 18. Release blockers

**For any GO** (per the decision rules; none can be closed by the developer alone):
1. **DET-1:** an authorized live evaluation. Needs written authorization and test accounts.
2. **DATA-1:** a dataset with real verification evidence. Needs the curator plus DET-1.
3. **APP-1:** an independent security assessment, with Critical/High findings resolved or
   formally accepted. Needs an assessor.
4. **BAK-1:** off-host backups active and a restore rehearsed from the off-host copy. Needs a
   destination and credentials.
5. **ENG-4:** protect `main` so that a release is reproducible from a reviewed, CI-checked
   branch. Needs the repository owner.

**Also needed for a CONDITIONAL GO** (restricted internal deployment):
- ENG-1: **met** (run 46453201836);
- written risk acceptance by an authorized owner, naming the restricted scope;
- unverified sites excluded or explicitly accepted;
- the limitations in §16 disclosed to users.

## 19. Rollback plan

The release changes no database schema (still the Phase 8 schema), so rollback needs no data
migration.

1. **Before upgrading:** `sh deploy/backup.sh` (encrypted, verified) and note the previous
   commit SHA.
2. **Roll back:**
   - `git checkout <previous SHA> -- .` in the deployment checkout;
   - `docker compose build`;
   - `docker compose up -d`. One API container per volume, as always.
3. **Data:** older code reads the same schema, and results stored with the new rule values
   (`response_truncated`, `response_invalid`) are free strings that the older dashboard shows as
   is.
4. **If the database was damaged:** `restore.sh --rehearse`, then `restore.sh --apply` with the
   pre-upgrade backup.
5. **Live report:** remove `USERNAME_INTEL_LIVE_REPORT` if the older API does not know it (it
   ignores unknown variables).

## 20. Final decision: NO-GO

**Why not GO:** only these GO conditions are met: "DET-3 resolved and regression-tested",
"full local test matrix passing" and "hosted CI green on the release candidate". Unmet:
- there is no live evaluation, no real verification evidence for the dataset, and no
  independent security assessment;
- off-host backups are not active.

**Why not CONDITIONAL GO:** a conditional GO needs an authorized owner who accepts the remaining
risks for an explicitly restricted internal deployment, and a hosted CI run. The hosted run
now exists; the risk acceptance does not.
The developer cannot accept risk on the owner's behalf.

**Why NO-GO is mandatory:** the decision rules require it while
live evaluation is required but not authorized, and while the platform's security posture
cannot be substantiated by an independent assessment.

The acceptance criteria were not lowered.
