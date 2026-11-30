# Phase 10I: dashboard release review

- **Readers:** the release reviewer.
- **Method:** automated tests plus a browser walkthrough on 2026-11-30. The production build
  (`next build`, standalone server) ran against `tests/dev_stack.py`: the real API, engine and
  SQLite, scanning 9 local mock sites, with no external site contacted. This is the developer's
  review, not a usability study or an accessibility audit.

## 1. Function checklist

| Function | Result | Evidence |
|---|---|---|
| Login | ok | browser; `routes.test.ts` (rate limit, same-origin, bad password) |
| Session expiration (absolute, idle) | ok | `security.test.ts`, `routes.test.ts` |
| Logout | ok | browser: redirected to `/login` |
| Session revocation | ok | browser: the old cookie replayed after logout → `/api/jobs` 401 and pages redirect to `/login`; "sign out everywhere" in `routes.test.ts` |
| CSRF protection | ok | `routes.test.ts`, `hardening.test.ts` (origin, Sec-Fetch-Site, token) |
| Job creation | ok | browser: 2 usernames × 9 sites, 18 checks, completed |
| Job cancellation | ok | `components.test.tsx`, `test_api.py` (idempotent cancel) |
| Live progress | ok | browser (progress to 18/18); integration test through Caddy |
| SSE reconnect | ok | integration test: `Last-Event-ID` resume after a dashboard restart |
| Result pagination | ok | `components.test.tsx` (Next / offset), `test_api.py` |
| Result explanations | ok | rule, conflicting signals, uncertainty, access-control flag (`components.test.tsx`) |
| Export | ok | browser: CSV 200 `text/csv`; JSON and CSV in `test_export.py` |
| Dataset readiness | **new**, ok | browser: 9 enabled, 9 unverified, gaps listed, matches the API |
| API health | ok | Overview and Settings; `api_unreachable` states in tests |
| Storage health | ok | Settings (operator principals); Overview now points there (it wrongly said the API exposes no storage statistics) |
| Error states | ok | `components.test.tsx` (storage_unavailable, auth), BFF error mapping |
| Responsive layout | ok | Dataset page at 390 px: no horizontal page overflow; tables scroll inside their panel |
| Accessibility | basic checks ok | verdicts use text + symbol + colour; table headers use `scope` (the Dataset table also has a caption; the results and history tables do not); skip link; labelled form controls. **No audit** with assistive technology was done. |
| Loading and empty states | ok | streamed `loading.tsx`; "No scans yet" empty state |
| Console errors | none | browser walkthrough |

## 2. How uncertainty is communicated

| Requirement | Where |
|---|---|
| `found` is a public-profile signal, not proof of identity | results notice; job page footer; scan form acknowledgement |
| `not_found` is not proof that the person has no account | results notice (new wording: "not that the person has no account anywhere") |
| `unknown` stays visibly distinct | its own badge (`?`, warning colour), never grouped with not found |
| `blocked` never appears as missing | its own badge (`⊘`); "never counted as not found" |
| A network error is not evidence of absence | `error` badge (`!`); notice: "never evidence of absence" |
| Confidence is heuristic | every confidence shows "(heuristic)", with a tooltip saying "Not a probability" (results and live job views) |

## 3. Changes made in Phase 10

1. **Dataset page** (`/dataset`, nav item "Dataset"):
   - readiness totals, evidence (dataset version, live report or "None", ignored-report reason);
   - gap counts;
   - a per-site table: status badge, test accounts, live evidence, what is still missing for
     `verified`.
2. **Overview:** "Verified (live evidence): X of N" in the Dataset panel; the stale storage notice
   was replaced by links to Dataset and Settings.
3. **Results and live job views:** heuristic confidence labels; the uncertainty notice now covers
   `not_found` and errors explicitly.
4. **BFF:** `readiness_unavailable` passes through as a documented operational state. Before, a
   well-formed 503 became a generic "unexpected response", and the walkthrough caught it.
5. **API:** readiness is judged under the URL policy the API runs with. Before, the walkthrough
   showed all 9 dev sites "excluded" while the API scanned them.

Not exposed: API keys, stack traces, raw response bodies, searched usernames on the Dataset
page.

## 4. Not done

- **Evaluation report access:** synthetic benchmark reports are CI artifacts
  (`quality-reports`). The dashboard shows the live report's evidence through readiness, and
  doesn't browse report files. Adding that would need a report store in the API; it is not
  needed for this release.
- **Accessibility:** no screen-reader or WCAG audit.
