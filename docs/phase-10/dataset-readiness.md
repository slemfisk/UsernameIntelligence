# Phase 10D: dataset readiness

- **Status:** the bundled dataset has **1 site, 0 verified**. The platform's coverage is a
  one-site sample; nothing here supports a claim of broad site coverage.
- **Readers:** the release reviewer and the dataset curator.

## 1. Current bundled dataset (`data/sites.json`, version `1e9a7e213a58`)

`uv run username-intel dataset readiness --dataset data/sites.json` (2026-11-30):

```
Dataset readiness (1e9a7e213a58): rejected 0, excluded 0, needs_work 0, unverified 1, verified 0 of 1 site(s), 1 enabled
Gaps: missing explicit id 0, missing languages 0, missing not found definition 0, weak detection definition 0,
      fewer than 2 missing test accounts 1, url policy failures 0, regex policy failures 0, missing live evidence 1
Live evidence: none; latest self-reported last_verified: none
  github  unverified  id=explicit lang=en known=2 missing-tests=0 regex=safe subset policy=compatible
          evidence=none: no authorized live evaluation of this site
          gaps: fewer than 2 missing_test accounts; no authorized live evaluation
```

| Status | Count |
|---|---|
| verified | 0 |
| unverified | 1 (GitHub) |
| needs_work | 0 |
| excluded | 0 |
| rejected | 0 |

**Phase 10 changes to the data:** GitHub got an explicit `id: "github"` (the same as its derived
ID, so stored history keeps its identity) and `languages: ["en"]` (the API answers in English).
No missing-test accounts were added: confirming that a name does not exist needs a live
request, which was not authorized. GitHub stays `unverified`, **not** `verified` just because it
is the only site.

## 2. The readiness rules (enforced in code)

`src/username_intel/evaluation/readiness.py`; tests in `tests/test_quality.py` and
`tests/test_api.py`.

| Status | When |
|---|---|
| `rejected` | the site has a validation error or security finding (if any site does, the whole dataset is refused and `refused: true`) |
| `excluded` | valid, but disabled or excluded by the URL policy **the API runs with** |
| `needs_work` | usable, with quality warnings (weak or generic signatures, fewer than 2 known accounts, single-word soft-404 titles, duplicate templates) |
| `unverified` | no warnings, but at least one verification gap |
| `verified` | no gaps (below) |

**Verification gaps** (each is listed per site):
- no explicit stable `id`;
- no declared `languages`;
- no existence definition or no not-found definition;
- fewer than 2 `known` accounts, or fewer than 2 `missing_test` accounts;
- no authorized live evaluation of **this exact dataset** (same SHA-256);
- a live evaluation that isn't clean: fewer than 2 correct `found` and 2 correct `not_found`,
  or any case not answered as expected (unknown, blocked and error count as not clean).

**Why the status can't be raised by hand:**
- **Self-reported fields are ignored.** `status`, `last_verified` and `verified_by` are shown as
  the dataset's claim, never used.
- **Only live evidence counts:** a synthetic report is refused, and so is a report for another
  dataset version (the CLI exits 1 and says why; the API and dashboard show
  `live_report_ignored`).
- **Deterministic:** the same dataset file and report always give the same result.

## 3. Dataset quality report

`dataset readiness` (text or `--json`), `GET /api/v1/datasets/readiness` and the dashboard's
**Dataset** page all show the same report:
- **totals by status:** total, enabled, excluded, rejected, needs_work, unverified, verified;
- **counts of gaps:**
  - missing explicit IDs;
  - missing language metadata;
  - missing not-found definitions;
  - weak detection definitions;
  - fewer than 2 missing-test accounts;
  - URL-policy failures;
  - regex-policy failures;
  - missing live evidence;
- **per site:** status, explicit ID, languages, known and missing-test counts, signature kinds,
  regex and URL-policy result, last live evaluation, reliability evidence, warnings and
  remaining gaps;
- the dataset version and checksum, the live report used (or why one was ignored), and the
  latest self-reported `last_verified`.

## 4. Schema change: `missing_test`

An optional list of 1–10 unique usernames confirmed not to exist on the site (DATA-2). A name
may not appear in both `known` and `missing_test`. Older datasets load unchanged (the field
defaults to absent). `data/schema.json` was regenerated; `tests/test_dataset.py` checks that it
is current.

## 5. Third-party datasets

**Nothing was imported.** If WhatsMyName or any other dataset is considered later:

- **Licence:** WhatsMyName's data is CC BY-SA 4.0. Importing it makes the dataset a derivative:
  attribution is required, and the combined dataset must be shared under the same licence. The
  `license` field of `data/sites.json` already says so.
- **Provenance:** record the source repository, commit and date for every imported site (for
  example in `verified_by` or a provenance file). Never mix sources without that record.
- **Incompatible licences:** do not combine a share-alike source with sources under
  incompatible terms in one file. Keep them separate or get permission.
- **Readiness:** imported sites start `unverified` or worse. Importing never makes a site
  verified.

## 6. Acceptance

| Criterion | Status |
|---|---|
| Readiness is deterministic | yes: a pure function of the dataset file, the policy and one optional live report |
| Cannot be elevated without evidence | yes: tested (self-reported status, synthetic and other-version reports are all ignored) |
| Every bundled site has an explicit status | yes: GitHub `unverified`, gaps listed |
| Unverified clearly distinguished from verified | yes: CLI, API and dashboard |
| Dashboard displays readiness accurately | yes: checked in a browser against the dev stack (9 mock sites, 9 enabled, 9 unverified, consistent with the running API's policy); see `dashboard-release-review.md` |
