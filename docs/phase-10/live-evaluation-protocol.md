# Phase 10E: authorized live evaluation protocol

**Status: NOT PERFORMED.** No written authorization, approved scope or evaluator-controlled
test accounts exist, so no live request was sent to any real site in Phase 10 (or before). This
document and the guard rails in `src/username_intel/evaluation/live.py` are ready for use once
those exist.

- **Readers:** the operator who will run an evaluation, and whoever authorizes it.

## 1. Prerequisites (all required, none can be simulated)

1. **Written authorization:** a document or ticket, stored outside the repository, naming:
   - who authorizes the evaluation and on what basis (your own accounts, the site's published
     testing policy, or a written agreement with the site);
   - the sites and hosts;
   - the period of validity.
2. **Approved scope:** at most 10 sites, all already in the dataset and enabled. The hosts their
   `uri_check` requests are the `approved_hosts`.
3. **Test accounts:**
   - **Existing:** 2–3 per site, controlled by the evaluator, or the site's own documented test
     accounts.
   - **Missing:** 2–3 per site, names the evaluator has confirmed do not exist. Use long random
     names, never a real person's name.
4. **Expected outcomes, written down before the run:** an existing account must be `found`; a
   missing name must be `not_found`.
5. Accounts of other people are never used.

## 2. Allowlist (the only input)

```json
{
  "scope": "Verify the GitHub definition before release RC1 (2026-12)",
  "authorization": {
    "authorized_by": "<name or role of the signatory>",
    "reference": "<ticket or document ID, e.g. SEC-123>",
    "granted_on": "2026-12-01",
    "expires_on": "2026-12-31",
    "accounts_controlled_by_evaluator": true
  },
  "approved_hosts": ["api.github.com"],
  "sites": [
    {"site_id": "github",
     "exists": ["<account you control>", "<second account you control>"],
     "missing": ["zz-<random>-1", "zz-<random>-2"]}
  ]
}
```

Keep the allowlist file private: it contains usernames. It is never committed and never part of
a report.

**Validated before the first request** (`load_allowlist`; any failure exits without network):
- the schema is strict, with no unknown fields;
- `scope` is 10–1000 characters;
- the authorization is complete and **current** (`granted_on` ≤ today ≤ `expires_on`);
- `accounts_controlled_by_evaluator` must be `true`;
- every site is an enabled dataset site, and its request host is in `approved_hosts`;
- every site lists both classes, 1–3 names each, with no name in both;
- at most 10 sites.

## 3. Running it

```sh
uv run username-intel quality live \
  --dataset data/sites.json --sha256 <expected dataset checksum> \
  --allowlist /secure/allowlist.json --confirm-authorized \
  --output live-report.json
```

Without `--confirm-authorized` the command refuses, with exit code 2.

**Enforced in code (not configurable):**
- one request at a time;
- at least 2 s between requests to the same host;
- no control (random-username) requests;
- the transport's bounded retry policy, no other retries;
- the normal URL policy, DNS validation (global addresses only, pinned connection) and redirect
  re-validation;
- no proxies, no cookies or credentials, no CAPTCHA, WAF or login bypass, no rotation of
  anything, no arbitrary URLs: requests are built only from the dataset templates.

**Stop conditions:** the **whole run** stops, and nothing tries to get past the stop. Exit code
1, `STOPPED EARLY:` in the report.

| Condition | Detected as |
|---|---|
| CAPTCHA, firewall or bot challenge | verdict `blocked` |
| Access denial, login wall | verdict `blocked`, **or** HTTP 401, 403, 407 or 429 of any kind (even a plain 403 that detection calls `unknown`) |
| Rate limiting (429, Retry-After, rate-limit pages) | verdict `blocked` |
| Unexpected redirect | rule `redirect_not_followed` or `redirected_elsewhere` |
| Repeated server errors | the 2nd transport error or HTTP 5xx in the run |

After a stop:
- do not rerun the same scope the same day;
- record the stop in the evaluation record;
- if a site signalled that automated requests are unwelcome, remove it from the scope for good.

## 4. The report

`live-report.json` (format `username-intel-quality/1`, `kind: "live"`):

| Required item | Field |
|---|---|
| Evaluation ID | `evaluation_id` (random, 128 bits) |
| Evaluation timestamp | `evaluated_at` |
| Approved scope | `scope`: statement, authorization reference, validity, approved hosts, site IDs. **Not** the authorizer's name. |
| Site ID | `cases[].site_id` |
| Test case ID | `cases[].fixture_id`, e.g. `live:github:exists:0` (allowlist position, never the username) |
| Expected classification | `cases[].expected` |
| Actual classification | `cases[].verdict` |
| Explanation | `cases[].rule` and `cases[].signals` |
| Response category | `cases[].verdict` class: decisive (`found`/`not_found`), `unknown`, `blocked` or `error` |
| Confidence score | `cases[].confidence` and `confidence_level`. Heuristic, not a probability. |
| Decisive or not | `found` / `not_found` are decisive; everything else is not |
| Stopped, and why | `stopped`, `stop_reason` |

The report also records the dataset version and SHA-256. It contains no passwords, cookies,
API keys, response bodies or usernames.

**Isolation:**
- `kind: "live"` reports are never merged with synthetic results;
- `dataset readiness --live-report` accepts only live reports for the same dataset checksum;
- the API reads one only if an operator sets `USERNAME_INTEL_LIVE_REPORT`.

## 5. After the run

1. `uv run username-intel quality show live-report.json`: review every case not answered as
   expected.
2. `uv run username-intel dataset readiness --live-report live-report.json`: see which sites
   are now `verified`. A site needs ≥ 2 correct answers per class, no wrong answers, and the
   dataset metadata in `dataset-readiness.md`.
3. Commit the report (it holds no usernames) under `docs/evidence/` with the authorization
   reference, and set `USERNAME_INTEL_LIVE_REPORT` on the API if the dashboard should show it.
4. Any change to the dataset changes its checksum. The report then no longer counts: re-evaluate.

## 6. Evaluation record template

```
Evaluation ID:            <from the report>
Date / time (UTC):        <evaluated_at>
Authorization reference:  <reference>        Authorized by: <kept in the authorization record>
Approved hosts / sites:   <list>
Dataset version / SHA-256:<version> / <sha256>
Release candidate commit: <sha>
Operator:                 <name>
Result:                   completed | STOPPED EARLY (<stop_reason>)
Cases (exists / missing): <n> / <n>; correct <n>; not as expected <n> (list IDs)
Sites verified after run: <ids>
Notes / site responses:   <anything the sites signalled>
```

## 7. Acceptance

| Criterion | Status |
|---|---|
| Live evaluation stays opt-in | yes: `--confirm-authorized`, never in CI or the API (tests) |
| Scope validated before execution | yes: authorization, validity, approved hosts, both classes (tests) |
| Safety limits enforced | yes: 1 request at a time, ≥ 2 s per host, stop conditions (tests against the local mock server) |
| Live results isolated from synthetic | yes |
| No site verified without evidence | yes: `dataset-readiness.md` |
| Live test performed in this assignment | **no**: no authorization or test accounts |
