# Phase 10G: external security assessment

**Status: PENDING.** No penetration test, external code review or independent security
assessment has taken place. Automated tests and the developer's internal review are not an
assessment, and nothing in this repository should be read as one.

- **Readers:** whoever commissions the assessment, and the assessor.

## 1. Kinds of evidence (kept separate)

| Kind | What exists | Where |
|---|---|---|
| Automated testing | Python (843 on Linux), frontend and container integration (11 checks) tests; secret scanning; pin check; dependency audits | `docs/release-readiness.md` § test matrix |
| Internal review | threat model (19 threats), transport review, this phase's audit | `docs/threat-model.md`, `docs/operations.md`, `docs/phase-10/repository-audit.md` |
| Independent external assessment | **none** | — |

## 2. The package

`docs/security-review.md` contains:
- the architecture diagram, deployment topology and trust boundaries (TB1–TB7);
- the authentication design, authorization model, session management, CSRF protection and rate
  limits;
- the API and BFF endpoint inventories and BFF request restrictions;
- URL validation, DNS rebinding protection, SSRF protections and redirect restrictions;
- dataset parsing, regex safety and response processing (including the Phase 10 integrity stage);
- SQLite security and the backup/restore design;
- Docker security, secrets handling, and logging and sensitive-data handling;
- known limitations, reproduction instructions and a test evidence index.

Supporting documents: `docs/threat-model.md`, `docs/operations.md`,
`docs/release-readiness.md`.

## 3. Reviewer scope

Please assess, against the release candidate commit:

1. **Authentication and authorization:** operator login, API keys, owner scoping, operator-only
   status.
2. **Session lifecycle and revocation:** expiry, idle timeout, logout, "sign out everywhere",
   restart behaviour, cookie attributes.
3. **SSRF and DNS rebinding:** `engine/url_policy.py`, `engine/transport.py` (including the httpx
   private-pool integration).
4. **Redirect handling:** per-hop re-validation, cross-host credential stripping, loops.
5. **URL template validation:** dataset templates, `{account}` encoding, host scope.
6. **Dataset parser safety:** a malicious `sites.json` (size, nesting, duplicate keys, schema
   bypasses).
7. **Regex denial of service:** the restricted `charset` grammar and its input cap.
8. **Resource exhaustion:** body caps, concurrency and job limits, SSE limits, rate limiters,
   storage limits.
9. **Job isolation:** one principal reading or controlling another's jobs, results, exports or
   streams.
10. **SSE access control:** event streams through the BFF relay, `Last-Event-ID` handling.
11. **BFF request validation:** can any browser input choose an upstream path, header, method or
    destination?
12. **Docker network exposure:** published ports, network isolation, egress.
13. **Backup and restore security:** plaintext exposure, key handling, restore integrity.
14. **Secret leakage:** bundles, images, logs, error responses, git history.
15. **Logging and privacy:** usernames, tokens and headers in logs; log injection.

**Rules of engagement:**
- test only the assessor's own deployment of the release candidate, using `tests/dev_stack.py`
  or `deploy/` with mock sites;
- never point scans at third-party sites;
- coordinate any test of a deployed instance with the owner beforehand.

## 4. Findings process

Every finding is tracked in the table below, or in an issue linked from it:

| Field | Content |
|---|---|
| Finding ID | `EXT-<n>` |
| Severity | Critical, High, Medium, Low or Informational |
| Affected component | file, endpoint or service |
| Evidence | what the assessor observed |
| Reproduction steps | exact steps against a local deployment |
| Remediation | the fix, or the reason it is accepted |
| Regression test | the test that fails before the fix and passes after |
| Verification status | open / fixed (commit) / verified by assessor / accepted (by whom, date) |

**Before any GO decision:**
- every Critical and High finding must be fixed and verified;
- if one is not, it must be explicitly accepted, in writing, by an authorized decision-maker,
  with a reason and an expiry date.
- Medium findings need a fix or a dated plan.

### Findings register

| ID | Severity | Component | Status |
|---|---|---|---|
| — | — | — | no external assessment has taken place, so there are no external findings |

Internal findings (APP-*, DEP-*, etc.) are in `docs/release-readiness.md` and are not a
substitute for this register.

## 5. Acceptance

| Criterion | Status |
|---|---|
| Assessment package complete | yes (`docs/security-review.md`, updated in Phase 10) |
| Reviewer scope documented | yes (§3) |
| Findings tracked | process and register ready; **no external findings exist** |
| Critical/High resolved or accepted | no external findings; internal High findings are in release-readiness |
| External review | **PENDING**: requires an independent assessor |
