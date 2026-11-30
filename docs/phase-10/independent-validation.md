# Phase 10C: independent detection validation

**Status: PENDING.** No independent reviewer has validated the detector. Everything below is a
procedure, ready to be handed over; nothing in it has been carried out by anyone other than the
developer.

- **Readers:** the person commissioning the review, and the independent reviewer.

## 1. What exists today, and its limits

| Corpus | Cases / sites | Written by | Used to develop the rules? | Status |
|---|---|---|---|---|
| Original (`evaluation/corpus.py`, version `1`) | 59 / 16 | the developer | **yes**: every Phase 8 rule has a fixture here | 59/59 as labeled |
| Holdout (`evaluation/holdout.py`, `holdout-1`) | 118 / 25 (12 languages) | the same developer, after the Phase 8 rules were frozen | **partly**: 4 of its cases informed the Phase 10 fixes (DET-3, DET-5) | 117/118 as labeled; the first run (113/118) is frozen evidence |

**Limits that independent validation must address:**
- **Same author:** the person who wrote the rules also wrote both corpora. Shared blind spots
  are likely; a case the author didn't think of is in neither corpus.
- **Synthetic responses:** they model situations, not real sites. Neither corpus says how often
  each situation occurs, so no metric here is real-world accuracy.
- **Holdout no longer fully unseen:** after baseline update 1, `h-jsonv2-truncated`,
  `h-softlike-404-pipe` and `h-fr/pt-missing-unaccented` are development evidence.
- **Labels are the author's judgement:** "what a careful, conservative detector should answer"
  is a choice that a reviewer may disagree with.

## 2. Obtaining an independent reviewer

The reviewer must:
- **not** have written or reviewed the detection rules (`engine/detection.py`, `soft404.py`,
  `blocking.py`, `confidence.py`) or either corpus;
- be able to read HTTP responses and JSON/HTML at the level of a web developer or QA engineer;
- agree to the rules in §4, in particular to not change the detector;
- sign or otherwise attribute the final report (name or organisation, date, commit SHA).

Candidates include a QA engineer or security tester from outside the project, or a contracted
reviewer. The person commissioning the review records who they chose and why they are
independent. The developer does not choose the reviewer's labels.

## 3. Protocol

### 3.1 Hand-over package (prepared by the developer)

1. The release candidate commit SHA, and the repository at that commit.
2. `docs/detection-quality.md` (methodology, metrics and evidence hierarchy) and this document.
3. **Option A: review the existing corpora.** Give the reviewer `uv run username-intel quality
   benchmark --corpus original --json` and `--corpus holdout --json` *with the `expected` field
   removed* (see §3.3). The reviewer labels every case before seeing the detector's answer.
4. **Option B (stronger): a new corpus.** The reviewer writes cases from their own knowledge of
   how sites answer, in the `Fixture` format (`evaluation/models.py`). They must not open the
   detection rules first. Recorded real responses may be used only with sensitive data removed:
   no real usernames of other people, cookies or tokens.

### 3.2 Freezing labels

- **Format:** labels live in Python source (`Fixture.truth`, `Fixture.expected`).
- **Digest:** `benchmark.label_digest(corpus)` is a SHA-256 over every fixture's
  `(id, truth, expected)`, printed in every synthetic report (`Label digest:`) and pinned in
  `tests/test_quality.py::LABEL_DIGESTS`.
- **Before the first run:**
  - the reviewer's corpus gets a new version (e.g. `independent-1`);
  - its digest is recorded in the reviewer's report and committed in the same commit as the
    corpus;
  - that commit's SHA is the freeze point.
- **After the freeze:**
  - changing a label changes the digest, which fails CI;
  - the only way through is an edit to `LABEL_DIGESTS` in a reviewed commit whose message says
    why. Silent relabeling is therefore visible in the history.
  - The detector's answers on the first run are saved verbatim (as
    `docs/evidence/holdout-1-first-run.txt` was) and never edited.

### 3.3 Blind labeling (Option A)

```sh
uv run username-intel quality benchmark --corpus holdout --json > full.json
uv run python -c "import json; d=json.load(open('full.json')); \
  [c.pop(k) for c in d['cases'] for k in ('truth','expected','verdict','confidence','confidence_level','rule','decisive_signal','signals')]; \
  json.dump(d['cases'], open('blind.json','w'), indent=2)"
```

The reviewer receives `blind.json` (case IDs, sites, categories and scenarios; no labels and no
answers) and the fixture responses, but not `full.json`. The responses live in
`evaluation/holdout.py` next to the labels, so give the reviewer an extract of the `r(...)`
response definitions, not the file itself. For every case they record:
- truth (exists / missing / indeterminate);
- the verdict a careful detector should give;
- a one-line reason.

### 3.4 Running the benchmark (no rule changes)

```sh
git checkout <release candidate SHA>
uv sync --frozen
uv run pytest -q tests/test_quality.py      # the corpus and its label digest are intact
uv run username-intel quality benchmark --corpus <original|holdout|independent-1> --json --output result.json
```

The reviewer runs the command themselves. Nobody edits `src/username_intel/engine/*` during the
review; `git diff <SHA> -- src/` must be empty when the result is recorded.

### 3.5 Recording disagreements

For every case where the reviewer's label differs from the detector's answer or from the
developer's label, record:

| Field | Meaning |
|---|---|
| case ID | fixture ID |
| reviewer label | truth and expected verdict |
| developer label | if the case is in an existing corpus |
| detector answer | verdict, rule, confidence |
| classification | detector wrong / developer label wrong / genuinely ambiguous |
| severity | Critical, High, Medium, Low or Info (a false `found` on a missing account is at least Medium) |
| explanation | why |

Disagreements between the reviewer and the developer are reported, not resolved by majority:
both labels stay in the report.

### 3.6 Reporting uncertainty

Report every metric from the quality report, with its 95% Wilson interval:
- precision, recall and F1;
- false-positive and false-negative rates;
- expected-verdict agreement;
- decisive, unknown, blocked and error rates;
- per-site and per-category results;
- confidence distributions.

Rules:
- `unknown`, `blocked` and `error` are never negatives.
- No case may be excluded without being listed with a reason; excluded cases are reported
  separately, with their count.
- Confidence is a heuristic evidence strength; it must not be reported as a probability.
  Calibration statements require at least 200 decisive *live* labeled answers.
- State the sample size next to every percentage. With ~100 cases a 95% interval is several
  points wide, and a difference of 1–2 cases is not a meaningful change.

### 3.7 The review report

The report is signed or attributed: reviewer name or organisation, independence statement, date
and commit SHA. It contains:
- the corpus version and label digest;
- the commands run and their exit codes;
- the metrics with intervals;
- the disagreement table;
- the reviewer's conclusion, in their own words.

It is committed under `docs/evidence/` without edits by the developer. A response from the
developer goes in a separate file.

## 4. Synthetic versus live validation

| | Synthetic (both corpora, any independent corpus) | Live (`quality live`) |
|---|---|---|
| What it shows | that the rules answer the modeled situations as labeled | how real sites answer today |
| Needs | nothing external | written authorization, approved scope, evaluator-controlled accounts |
| Report kind | `synthetic` | `live`; never merged with synthetic results |
| Can make a site `verified` | **never** | only through `dataset readiness` rules |

An independent synthetic review raises confidence in the *rules*. It does not replace live
evaluation of the *sites* (`live-evaluation-protocol.md`).

## 5. Acceptance (this phase)

| Criterion | Status |
|---|---|
| Original corpus reproducible | yes: 59/59; label digest `147cb6d0…a4cd` pinned |
| Holdout corpus reproducible | yes: 117/118; label digest `b12dbd64…e69e` pinned; first run frozen |
| Frozen labels unchanged | yes: digests equal the Phase 9 corpus content |
| Known disagreements documented | yes: 1 open (DET-4), 4 resolved, in `holdout.py` and `docs/detection-quality.md` |
| Procedure documented | yes (this document) |
| External validation | **PENDING**: no independent reviewer yet |
