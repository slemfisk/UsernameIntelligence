# Detection quality

This document covers how detection quality is measured, what the confidence score means, the
Phase 8 detection changes and the safety limits on dataset-controlled input. Readers: dataset
maintainers and reviewers.

```sh
username-intel quality benchmark [--json] [--output quality.json]   # synthetic, no network
username-intel quality show quality.json                            # re-read a saved report
username-intel dataset audit [--dataset data/sites.json] [--json]   # dataset weaknesses
username-intel quality live --allowlist allow.json --confirm-authorized   # explicit opt-in only
```

## Benchmark architecture

```
evaluation/corpus.py    labeled fixtures: synthetic sites + the exact responses they give
evaluation/benchmark.py replays each fixture through build_request -> detect -> score
evaluation/metrics.py   confusion matrix and rates, overall and grouped
evaluation/calibration.py  reliability table, Brier, ECE, FP rate by level
evaluation/dataset_quality.py  the dataset audit
evaluation/report.py    the versioned JSON report and the CLI summary
evaluation/live.py      the allowlisted live workflow
```

- **Replay:** the benchmark replays recorded responses, so it is deterministic and needs no
  network. That makes it a direct test of the detection *rules*.
- **HTTPS check:** the test suite also serves every servable fixture from a local HTTPS mock
  server through the real transport (TLS, redirects, policy). It asserts that each gives the
  same verdict as the replay (`tests/test_quality.py::test_https_served_corpus_matches_the_replay`).
- **CI:** uses only this local infrastructure.

## The evaluation corpus (version 1)

The corpus has 59 fixtures on 16 synthetic sites under `https://bench.test/`. Each fixture has two
labels:

- **`truth`:** `exists`, `missing`, or `indeterminate` when the response can't tell (login wall,
  challenge, transport failure).
- **`expected`:** what a correct, *conservative* detector should answer from that evidence alone.
  Ambiguous evidence should give `unknown`, and a login wall `blocked`.

**Scenarios covered:**
- found and missing (JSON and HTML), dynamic templates (request IDs, timestamps);
- soft 404s in 7 languages (en, de, fr, es, nb, pt, ru) and English-phrase scoping;
- login wall, Cloudflare-style challenge, CAPTCHA on an error page, CAPTCHA script on a normal
  profile, rate limiting;
- redirects to the home page, a search page, a numeric profile ID, a listing, and off-site;
- shared status codes, conflicting signatures, an API whose format changed, a gateway 404;
- catch-all sites (checked with a control username), pathological JSON, a transport timeout;
- site-specific soft-404 titles, redirect paths, canonical paths and fingerprints.

**Recorded on purpose:**
- one false positive (`weaksite`: the existence signature also appears on its not-found page);
- one false negative (`privatesite`: private profiles answer exactly like missing ones).

These show that the metrics really detect errors, and that some errors come from the site
definition and can't be fixed by any rule.

**What the corpus is not:** it is hand-written and was built while studying the detector. A
perfect score shows that the rules behave as specified on known situations. It is *not* a
sample of real sites and not a real-world accuracy figure.

## The holdout corpus (holdout-1, Phase 9)

`username-intel quality benchmark --corpus holdout` runs 118 cases on 25 sites under
`https://holdout.test/`.

**How it was built:**
- It was written *after* the Phase 8 rules were frozen, and its labels were set **before** the
  detector was first run on it. That first run is kept verbatim in
  `docs/evidence/holdout-1-first-run.txt`.
- Disagreements are findings. The first run's five are frozen in
  `holdout.FIRST_RUN_DISAGREEMENTS`; the ones still open are `holdout.KNOWN_DISAGREEMENTS`, and CI
  fails on any new disagreement or any change to a known one. A label is never quietly edited to
  match the detector: `tests/test_quality.py::test_corpus_labels_are_frozen` pins a SHA-256 over
  every fixture's (id, truth, expected) for both corpora (`benchmark.label_digest`, also printed
  in every synthetic report).
- **Honest scope:** the same developer wrote both corpora. It is a holdout, not an externally
  sourced corpus.

**Coverage:**
- existing, missing, private and suspended profiles; a generic profile template (with a control);
  a catch-all site with CSRF tokens;
- soft-404 titles and headings; redirects (trailing slash, two hops, home with a query, signup,
  login, loop);
- 401, WAF CAPTCHA, challenge, 429 and DataDome; a CAPTCHA widget on a profile; a plain 403;
- conflicting JSON booleans and a type mismatch; dynamic content;
- malformed, empty, server-error and binary bodies, and JSON served as HTML;
- five transport failure kinds;
- the two dataset-limit cases (a weak signature, private profiles).

**Multilingual matrix:** every implemented language gets a found profile and the canonical
not-found phrase, plus its upper-case form, a punctuated form and a look-alike trap title on a
real profile. Accent-free spellings are included for fr, pt and es. There are also cases for:
- undeclared languages (no metadata, so English only: de, ru and pl pages stay `unknown`, an
  English page is `not_found`);
- an unsupported declared language (fi, including an English title on a Finnish-only site);
- a cross-language page (French on a German-only site).

| Language | en | de | fr | es | pt | it | nl | nb | sv | da | pl | ru |
|---|---|---|---|---|---|---|---|---|---|---|---|---|
| Canonical / case / punctuation / trap / found | ✓ | ✓ | ✓ | ✓ | ✓ | ✓ | ✓ | ✓ | ✓ | ✓ | ✓ | ✓ |
| Accent-free variant | – | – | ✓ (Phase 10; first run: unknown) | ✓ | ✓ (Phase 10; first run: unknown) | – | – | – | – | – | – | – |

**Results of the first run (Phase 9, frozen evidence):**
- 113 of 118 cases answered as labeled (95.8%, 95% interval 90.5–98.2%).
- Precision 97.2% [85.8–99.5], recall 97.2% [85.8–99.5].
- FPR 2.2% [0.4–11.3], FNR 2.8% [0.5–14.2].
- Decisive 70.3%, unknown 19.5%, blocked 5.1%, error 5.1%.

The five disagreements, with severities in `docs/release-readiness.md`:

| Case | Labeled | Detector | Nature |
|---|---|---|---|
| `h-jsonv2-truncated` | unknown | found | substring fallback on a malformed JSON body (DET-3) |
| `h-dynamic-sidebar-conflict` | unknown | found (lower confidence) | m_string at a non-m_code status only contradicts (DET-4) |
| `h-softlike-404-pipe` | not_found | unknown | "404 \| Site" is not a whole-title "404" (DET-5) |
| `h-fr-missing-unaccented` | not_found | unknown | matching is accent-sensitive (DET-5) |
| `h-pt-missing-unaccented` | not_found | unknown | matching is accent-sensitive (DET-5) |

No disagreement produced a false negative on a labeled case. One (DET-3) is an over-confident
answer on an indeterminate case. The detection rules were **not** changed in Phase 9 to improve
these numbers.

### Baseline update 1 (Phase 10)

The Phase 10 assignment required DET-3 to be fixed and DET-5 to be improved; DET-4 was to be
investigated without an automatic rule change. The detector changed; **no label changed** (the
label digests are the Phase 9 values: `147cb6d0…a4cd` original, `b12dbd64…e69e` holdout).

| Case | First run | Now | Resolution |
|---|---|---|---|
| `h-jsonv2-truncated` | found | unknown (`response_truncated`) | DET-3 fixed: response integrity stage |
| `h-softlike-404-pipe` | unknown | not_found | DET-5: "404" as a whole title segment |
| `h-fr-missing-unaccented` | unknown | not_found | DET-5: accent-insensitive phrases |
| `h-pt-missing-unaccented` | unknown | not_found | DET-5: accent-insensitive phrases |
| `h-dynamic-sidebar-conflict` | found | found | DET-4 kept (see "Evidence hierarchy"); still a known disagreement |

Results after the update (`docs/evidence/holdout-1-baseline-update-1.txt`):
- 117/118 as labeled (99.2%, 95% interval 95.4–99.9%);
- TP 35, FP 1, TN 48, FN 1; precision and recall 97.2% [85.8–99.5];
- FPR 2.0% [0.4–10.7]; FNR 2.8% [0.5–14.2];
- decisive 72.0%, unknown 17.8%, blocked 5.1%, error 5.1%.

The original corpus is unchanged at 59/59.

**Read these numbers with care.** The four resolved cases were *seen* before the fixes:
- they are no longer unseen holdout evidence;
- the improvement from 113 to 117 is partly the holdout being used for development;
- independent evidence now needs a new corpus (`docs/phase-10/independent-validation.md`).

The fixes were also tested on cases that are in neither corpus (`tests/test_detection_phase10.py`):
other truncation shapes, encodings, separators, traps and cross-language cases.

## Metrics: exactly what each includes

The confusion matrix uses decisive answers (`found` / `not_found`) on cases labeled `exists` or
`missing`:

| | truth exists | truth missing |
|---|---|---|
| answered `found` | TP | FP |
| answered `not_found` | FN | TN |

**Undecided answers:** `unknown`, `blocked` and `error` are **never** negatives. They are counted
in `undecided_on_labeled` and in the rates.

| Metric | Definition | Includes |
|---|---|---|
| precision | TP / (TP + FP) | decisive answers only |
| recall | TP / (TP + FN) | decisive answers only |
| F1 | harmonic mean of the two above | decisive answers only |
| accuracy | (TP + TN) / decisive labeled answers | decisive answers only |
| coverage_recall | TP / all `exists` cases | undecided answers count as misses |
| decisive / unknown / blocked / error rate | share of *all* cases | everything |
| expected_agreement | answered exactly as `expected` | everything, including correct unknowns |

A ratio with a zero denominator is `null`, never a made-up number. Every proportion also comes
with a 95% Wilson interval (`intervals` in the report). F1 gets none because it is not a
proportion. The false-positive rate is FP / (FP + TN), and the false-negative rate is
FN / (FN + TP). Never read accuracy alone:
always read it with `decisive_rate` and `coverage_recall`.

**Grouping:** metrics are reported overall and per site, category, language (from the site's
`languages`), detection signature (the strongest supporting signal) and scenario.

## Confidence: what the score is

`engine/confidence.py` combines fixed signal weights by noisy-OR. The score is a **heuristic
strength of evidence**: it ranks how strongly a response supports its verdict.
- It was **not** fitted to labeled outcomes, so it is **not a probability** of being correct.
- It says nothing about who owns an account.
- Phase 8 does not change how it is computed. It only adds weights for the two new signals.

**What the calibration report does:**
- **Reliability table:** 10 bins, each with mean score, observed correctness and a 95% Wilson
  interval.
- **"If read as a probability" diagnostics:** Brier score and expected calibration error.
- **False-positive rate among `found` answers,** per confidence level.
- **The score distribution,** per verdict.

**What the synthetic corpus shows (benchmark v1):**
- Scores of 0.3–0.6 were always correct: the score is under-confident there. That's mostly status
  code + `m_code` at 0.35.
- The one false positive scored 0.84 (high). A weak site definition produces confident wrong
  answers, and confidence can't detect that.
- ECE is 0.30 with wide intervals.

**When calibration counts as "statistically justified":** never for the synthetic corpus. For
live labeled data, it needs ≥ 200 decisive answers and ≥ 30 in every populated bin. Even then,
the stored confidence is not changed: the report shows the empirical rate per bin next to it.

## Soft-404 detection and fingerprints

**Generic phrases (`engine/soft404.py`):**
- There are collections for en, de, fr, es, pt, it, nl, nb, sv, da, pl and ru.
- The collections used are chosen by the site's `languages` metadata. A site without it gets
  English only (as before).
- Phrases match **whole words** in the title or first heading, so "404" inside "Studio 4040" is
  not a match. A bare "404" counts only as the entire title.
- Phrases contained in the username are ignored.

**Site-specific `soft_404` metadata** (new, optional, in the dataset):

```json
"languages": ["de", "en"],
"soft_404": {
  "titles": ["That picture went missing"],
  "redirect_paths": ["/explore"],
  "canonical_paths": ["/notfound"],
  "fingerprints": ["e8a2ec8efc0aad9a"]
}
```

- **Matching:** every entry is matched literally (titles are escaped, never compiled as regexes)
  and conservatively. A site-specific match is strong not-found evidence (`soft_404_site_signature`,
  weight 0.75).
- **Conflicts:** if it occurs together with the existence signature, the answer is `unknown`.

**Fingerprints (`engine/fingerprint.py`):**
- **Inputs:** status, media type, a length band (with the username removed), and the normalized
  title, heading, canonical path and final path.
- **Normalization:** case-folded, the username replaced by `{account}`, digit runs and long hex
  tokens replaced by `#`, query strings dropped, capped at 120 characters.
- **Result:** the 16-hex-digit digest is stable across request IDs, timestamps and usernames. Only
  features and digests are used; no body is ever stored.

## Phase 8 detection changes (and the semantics they change)

Each change is backed by a corpus fixture that failed before it (measured baseline: 19/59
fixtures not answered as expected, 1 crash) and by a unit test in
`tests/test_detection_phase8.py`.

| # | Situation | Before | After |
|---|---|---|---|
| 1 | 200 page without the signature, title containing "404" digits ("Studio 4040") | `not_found` | `unknown` |
| 2 | redirect from the profile URL to a non-home page, profile signature present | `unknown` (conflict) | `found`, confidence lowered by `redirect_elsewhere` |
| 3 | same, signature absent (could be a numeric-ID profile or a listing) | `not_found` | `unknown` (configure `soft_404.redirect_paths` to make it `not_found`) |
| 4 | off-site redirect that was not followed | `not_found` | `unknown` |
| 5 | catch-all page with per-request nonces, checked with a control | `found` | `unknown` |
| 6 | non-English not-found page on a site declaring its language | `unknown` | `not_found` |
| 7 | English phrase on a site declaring only other languages | `not_found` | `unknown` |
| 8 | JSON nested > 64 levels | crash (`RecursionError`) | substring matching only |

**Unchanged:**
- a redirect to the home page is still `not_found`;
- every other existing rule;
- the meaning of every verdict, and the confidence formula.

**New signal kinds:** `soft_404_site_signature` (supports `not_found`) and `redirect_elsewhere`
(only lowers `found`).

**Explanation on every result.** Each result now carries a structured `explanation`:
- `rule`, e.g. `status_and_existence_signature`;
- `decisive` and `conflicting` signals;
- `uncertainty`: why the result is not a determination;
- `affected_by_blocking` and `transport_error`.

**Where it appears and compatibility:**
- **Storage:** migration v3 adds a nullable `explanation_json` column, so rows and reports
  written before Phase 8 load with `explanation: null`.
- **API and dashboard:** the API returns it, and the dashboard shows it in the evidence panel.
- **CSV:** the export columns are unchanged.

## Phase 10 detection changes

Unit tests: `tests/test_detection_phase10.py` (43 cases).

| # | Situation | Before | After |
|---|---|---|---|
| DET-3 | body declares or looks like JSON (content type, or starts with `{`/`[`) but is truncated: ends mid-string or before the document closes | `found` if the marker's bytes are present (substring fallback) | `unknown`, rule `response_truncated` |
| DET-3 | same, but malformed (syntax error, trailing data, undecodable encoding such as UTF-16) | `found` via substring | `unknown`, rule `response_invalid` |
| DET-3 | 2xx response declaring JSON with an empty body | `unknown` (no rule) | `unknown`, rule `response_truncated` |
| DET-3 | JSON nested deeper than 64 levels | substring matching only | `unknown`, rule `response_invalid` |
| DET-5 | title `404 \| Site`, `Site - 404`, `404 · Site` (a whole segment between spaced separators) | `unknown` | `not_found` |
| DET-5 | `Page non trouvee`, `Pagina nao encontrada` (accents missing) on a site declaring that language | `unknown` | `not_found` |

**Unchanged:**
- **JSON handling:**
  - valid JSON is parsed and matched exactly as before, including with a leading UTF-8
    byte-order mark;
  - a non-2xx response with an empty body is not an integrity failure (a 404 without a body is a
    normal API answer);
  - access control is checked first: a 429 with a broken JSON body is still `blocked`;
  - oversized bodies never reach detection: the transport refuses anything over 2 MiB
    (`TOO_LARGE`, verdict `error`);
  - HTML and text bodies are not held to JSON rules.
- **Phrase matching:**
  - it stays whole-word and scoped to the site's declared languages;
  - accent folding applies to both sides (phrase and page) and to the username guard.
- **"404" titles:** "404" is still not a not-found title when it sits inside a word or number
  ("Studio 404", "Room 1404"), lacks spaced separators ("404-Site"), or is part of the username.

**Compatibility:** rules are stored and shown as free strings. The two new values need no
migration, and older results keep their stored rules.

### Evidence hierarchy (DET-4)

From strongest to weakest, for a `found` answer:

1. access control or transport failure (decides `blocked` / `error` before anything else);
2. response integrity (a broken JSON document stops everything below it);
3. status code, when `e_code != m_code` (discriminating);
4. structural signature matches (JSON key/value, HTML element), then substring matches;
5. not-found title/heading phrases and site-specific soft-404 signs;
6. redirects, profile metadata and the random-username comparison.

**Two cases are treated differently:**
- **A not-found title** on a page that also carries the existence signature is a conflict:
  `unknown`.
- **A not-found substring in the body** (`m_string`) at a status that is not `m_code` only lowers
  confidence. The page has the discriminating status and the structural signature, and a
  sidebar or comment can quote "No such user" about someone else. Making this `unknown` would turn
  a correct answer (the holdout case's truth is EXISTS) into no answer.

**Decision: behaviour kept**, documented as a limitation; `h-dynamic-sidebar-conflict` stays a
known disagreement. A site whose not-found text appears on profile pages should use a structural
`m_string` or `soft_404` metadata instead.

## Regex and parsing safety

- **Dataset regexes (`Site.charset`, `regex_safety.py`):**
  - They must use a backtracking-bounded subset: single-character atoms with at most one
    quantifier each, at most 3 variable quantifiers, no groups, alternation, backreferences or
    lookarounds, at most 200 characters.
  - Input is capped at 256 characters (usernames are already capped at 100).
  - Patterns outside the subset are rejected when the dataset loads.
  - Measured before: `^(a+)+$` took 2 s at 26 characters, doubling with each character. Tests show
    that the worst allowed patterns run in milliseconds at the cap.
  - This bounds the cost; it doesn't prove a pattern correct.
  - **Isolation considered:** running regexes in a subprocess with a time limit would cost a process
    per check. The restricted grammar makes it unnecessary.
- **Bounded parsing:**
  - JSON responses are capped at 2 MiB by the transport, and nesting above 64 is not parsed
    (the response is then `unknown`, rule `response_invalid`).
  - HTML parsing reads at most 512 KiB, and title/heading text at most 1,000 characters
    (normalized to 300 for matching).
  - The dataset file is capped at 32 MiB, and absurd nesting is refused.
  - Dataset phrases are always escaped.

## Dataset audit

`username-intel dataset audit` is read-only and sorts findings by severity:

- **error:** validation failures, duplicate IDs or names; the API refuses the dataset.
- **security:** non-https templates, IP-literal hosts, forbidden headers, regexes outside the safe
  subset.
- **warning:**
  - missing or generic existence signatures;
  - a missing not-found signature with shared status codes;
  - one signature contained in the other;
  - fewer than 2 known accounts;
  - single-word soft-404 titles;
  - duplicate URL templates.
- **info:** derived (rename-unstable) IDs, missing `languages`, no `last_verified`.

The exit code is 1 if there are errors or security findings. The bundled `data/sites.json` has
0 errors, 0 security findings and 1 info finding (no `last_verified` date; Phase 10 added an
explicit `id` and `languages: ["en"]`).

## Live evaluation (explicit opt-in)

**Not by default:** never in CI, by default, or from the API.

**What it needs** (protocol: `docs/phase-10/live-evaluation-protocol.md`):
- an operator-written allowlist containing:
  - a `scope` statement;
  - a written `authorization`: who authorized it, where the document is kept, validity dates,
    and confirmation that the evaluator controls the accounts;
  - the `approved_hosts` every listed site must request;
- both existing and missing usernames for every site (no name in both);
- `--confirm-authorized`.

**Limits it enforces:**
- at most 10 sites and 3 usernames per class per site, all listed explicitly; nothing is
  discovered;
- one request at a time with ≥ 2 s between requests to a host, and no control requests;
- the run **stops** at the first blocked answer (CAPTCHA, challenge, login wall, access denial,
  rate limit) or HTTP 401/403/407/429 of any kind, the first unexpected redirect, or the second
  transport error / HTTP 5xx. It never
  tries to get past any of them.

**The report:**
- it is marked `live` and holds no usernames;
- it records an evaluation ID, the dataset version and checksum, and whether and why the run
  stopped;
- it records the scope: authorization reference, validity, approved hosts and sites, never the
  authorizer's name;
- it is never merged with synthetic results.

## Quality report format

`username-intel-quality/1` (JSON) contains:
- versions (benchmark, corpus, dataset with checksum) and the evaluation timestamp;
- metrics: overall, per site, per category, per language, per signature and per scenario;
- the calibration section;
- per-site diagnostics: detection method, known and missing coverage, soft-404 and redirect
  behaviour, confidence distribution, FP/FN/unknown/blocked counts, coverage sufficiency and an
  assessment;
- the list of insufficiently tested sites, the dataset findings, every case result and the
  limitations.

`quality show` refuses formats it doesn't know. A site with fewer than 2 known and 2 missing
cases is listed as insufficiently tested, and no reliability is claimed for it.

## Known limitations

- **Corpus:** small and hand-written (see above). Real-world accuracy needs live labeled
  evaluation, which needs authorization and test accounts.
- **Phrase lists and other languages:** the phrase lists are conservative. A not-found page in an
  undeclared language, or with unusual wording, stays `unknown` until the dataset gets
  `languages` or `soft_404` metadata.
- **Redirects:** a redirect to any non-home page is now `unknown` unless configured. That trades
  some `not_found` answers for fewer false negatives.
- **Fingerprints:** a length band can flip when dynamic content crosses a power of two. A
  configured fingerprint can then miss and the answer stays `unknown` (never wrong).
- **Confidence:** remains a heuristic, and calibration is not statistically justified with the
  data available.
- **Body text that quotes a not-found message** on a real profile only lowers confidence (DET-4);
  see the evidence hierarchy.
- **Accent folding** treats "trouvee" and "trouvée" alike in every declared language; a phrase
  list could in principle collide with an accent-distinguished word. No such case is known in the
  12 lists.
