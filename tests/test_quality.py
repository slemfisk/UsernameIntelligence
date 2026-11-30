"""Phase 8 evaluation framework: corpus, metrics, calibration, dataset audit, reports, CLI,
live-evaluation guard rails, the HTTPS-served corpus, and old-data compatibility.
Local infrastructure only: nothing here contacts a real site."""

import hashlib
import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import aiosqlite
import pytest

import username_intel.cli as cli
from username_intel.engine.check import check_site
from username_intel.engine.common import Verdict
from username_intel.engine.scheduler import HostLimits, Scheduler
from username_intel.engine.url_policy import UrlPolicy
from username_intel.evaluation.benchmark import label_digest, replay, run
from username_intel.evaluation.calibration import MIN_SAMPLES, calibrate
from username_intel.evaluation.corpus import CONTROL_NAME, CORPUS_VERSION, build_corpus
from username_intel.evaluation.dataset_quality import audit_data, audit_file
from username_intel.evaluation.holdout import (
    FIRST_RUN_DISAGREEMENTS,
    KNOWN_DISAGREEMENTS,
    RESOLVED_FINDINGS,
    build_holdout,
)
from username_intel.evaluation.live import AllowlistError, LiveRun, load_allowlist, run_live
from username_intel.evaluation.metrics import compute, grouped, wilson
from username_intel.evaluation.models import (
    QUALITY_REPORT_FORMAT,
    CaseResult,
    Fixture,
    Truth,
)
from username_intel.evaluation.report import build_report, load_report, save_report
from username_intel.models import Site
from username_intel.scan.export import ScanReport
from username_intel.scan.export import load_report as load_scan_report
from username_intel.scan.registry import SiteRegistry
from username_intel.storage.database import Database
from username_intel.storage.migrations import apply_migrations

from api_support import ALICE, Api, auth
from conftest import FetcherFactory
from factories import dataset, site, write
from mock_server import Handler, MockServer

pytestmark = pytest.mark.anyio
CORPUS = build_corpus()
HOLDOUT = build_holdout()
SITES = {s.id: s for s in CORPUS.sites}


def case(truth: Truth, verdict: Verdict | None, conf: float = 0.9, **kw: Any) -> CaseResult:
    base: dict[str, Any] = {
        "fixture_id": f"c{id(kw)}",
        "site_id": "s",
        "category": "coding",
        "language": "en",
        "scenario": "x",
        "truth": truth,
        "expected": verdict or Verdict.ERROR,
        "verdict": verdict,
        "confidence": conf,
        "confidence_level": "high" if conf >= 0.8 else "medium" if conf >= 0.5 else "low",
        "rule": "r",
        "decisive_signal": "e_string_json_structural",
        "signals": [],
    }
    return CaseResult(**(base | kw))


# --- corpus and benchmark -----


def test_every_fixture_has_an_explicit_label_and_a_known_site() -> None:
    assert CORPUS.version == CORPUS_VERSION
    assert len(CORPUS.fixtures) >= 50
    for f in CORPUS.fixtures:
        assert f.site_id in SITES
        assert f.truth in Truth
        assert f.expected in Verdict
    scenarios = {f.scenario for f in CORPUS.fixtures}
    for needed in (
        "login_wall",
        "captcha",
        "challenge",
        "rate_limited",
        "redirect_root",
        "generic_catch_all",
        "dynamic_template",
        "soft_404_de",
        "weak_signature_false_positive",
        "private_profile_false_negative",
    ):
        assert needed in scenarios


def test_the_detector_answers_every_fixture_as_labeled() -> None:
    """The regression guard for every Phase 8 detection change (and any future one)."""
    mismatches = [
        (c.fixture_id, c.expected.value, c.outcome.value)
        for c in run(CORPUS)
        if not c.matches_expected
    ]
    assert mismatches == []


def test_benchmark_is_deterministic() -> None:
    first = [c.model_dump() for c in run(CORPUS)]
    assert first == [c.model_dump() for c in run(build_corpus())]


def test_a_crash_is_recorded_as_an_error_never_a_pass(monkeypatch: pytest.MonkeyPatch) -> None:
    import username_intel.evaluation.benchmark as bench

    def boom(*_: object, **__: object) -> None:
        raise RecursionError

    monkeypatch.setattr(bench, "detect", boom)
    result = replay(SITES["jsonapi"], CORPUS.fixtures[0])
    assert result.crashed == "RecursionError"
    assert result.outcome is Verdict.ERROR


# --- metrics -----


def test_confusion_matrix_and_rates() -> None:
    cases = [
        case(Truth.EXISTS, Verdict.FOUND),
        case(Truth.EXISTS, Verdict.FOUND),
        case(Truth.MISSING, Verdict.FOUND),  # FP
        case(Truth.MISSING, Verdict.NOT_FOUND),
        case(Truth.EXISTS, Verdict.NOT_FOUND),  # FN
        case(Truth.EXISTS, Verdict.UNKNOWN),  # undecided: not a negative
        case(Truth.MISSING, Verdict.BLOCKED),
        case(Truth.INDETERMINATE, Verdict.ERROR),
    ]
    m = compute(cases)
    assert (m.tp, m.fp, m.tn, m.fn) == (2, 1, 1, 1)
    assert m.undecided_on_labeled == 2
    assert m.precision == pytest.approx(2 / 3, abs=1e-4)
    assert m.recall == pytest.approx(2 / 3, abs=1e-4)
    assert m.accuracy == pytest.approx(3 / 5, abs=1e-4)
    assert m.coverage_recall == pytest.approx(2 / 4, abs=1e-4)  # the unknown counts as a miss
    assert m.unknown_rate == pytest.approx(1 / 8, abs=1e-4)
    assert m.decisive_rate == pytest.approx(5 / 8, abs=1e-4)


def test_unknown_blocked_and_error_are_never_negatives() -> None:
    only_undecided = [
        case(Truth.MISSING, v) for v in (Verdict.UNKNOWN, Verdict.BLOCKED, Verdict.ERROR)
    ]
    m = compute(only_undecided)
    assert (m.tn, m.fn) == (0, 0)
    assert m.precision is None
    assert m.recall is None
    assert m.accuracy is None


def test_grouping() -> None:
    groups = grouped(
        [
            case(Truth.EXISTS, Verdict.FOUND, site_id="a"),
            case(Truth.MISSING, Verdict.FOUND, site_id="b"),
        ],
        lambda c: c.site_id,
    )
    assert groups["a"].tp == 1
    assert groups["b"].fp == 1


# --- calibration -----


def test_wilson_interval() -> None:
    assert wilson(0, 0) is None
    low, high = wilson(9, 10) or (0, 0)
    assert 0.59 < low < 0.6
    assert 0.98 < high < 0.99


def test_synthetic_data_is_never_called_calibrated() -> None:
    cal = calibrate([case(Truth.EXISTS, Verdict.FOUND)] * 500, synthetic=True)
    assert cal.statistically_justified is False
    assert "not a calibrated probability" in cal.score_meaning


def test_live_calibration_needs_enough_samples_per_bin() -> None:
    few = [case(Truth.EXISTS, Verdict.FOUND, 0.85)] * (MIN_SAMPLES - 1)
    assert calibrate(few, synthetic=False).statistically_justified is False
    many = [case(Truth.EXISTS, Verdict.FOUND, 0.85)] * MIN_SAMPLES
    assert calibrate(many, synthetic=False).statistically_justified is True
    thin_bin = many + [case(Truth.EXISTS, Verdict.FOUND, 0.15)] * 3
    assert calibrate(thin_bin, synthetic=False).statistically_justified is False


def test_brier_ece_and_false_positive_rate_by_level() -> None:
    cases = [case(Truth.EXISTS, Verdict.FOUND, 0.9)] * 9 + [case(Truth.MISSING, Verdict.FOUND, 0.9)]
    cal = calibrate(cases, synthetic=False)
    assert cal.brier_score == pytest.approx((9 * 0.01 + 0.81) / 10, abs=1e-4)
    assert cal.expected_calibration_error == pytest.approx(0.0, abs=1e-4)  # 0.9 vs 90% correct
    assert cal.false_positive_rate_by_level["high"] == pytest.approx(0.1)
    assert sum(cal.distribution["found"]) == 10


# --- dataset audit -----


def test_audit_separates_severities_and_never_modifies_the_file(tmp_path: Path) -> None:
    data = dataset(
        site(name="Good", id="good", known=["a", "b"], languages=["en"]),
        site(name="Dup", id="good", known=["a", "b"]),  # duplicate id
        site(name="Plain", uri_check="http://plain.test/{account}"),  # unsupported scheme
        site(name="Regex", charset="^(a+)+$", known=["aa"]),  # catastrophic regex
        site(name="Headers", headers={"Host": "evil.test"}),
        site(name="Conflict", e_string="Not", m_string="Not Found"),
        site(name="Copy", uri_check="https://api.github.com/users/{account}"),  # dup template
        site(name="Weak", known=["only"], e_string="ok"),
    )
    path = write(tmp_path / "sites.json", data)
    before = hashlib.sha256(path.read_bytes()).hexdigest()
    findings, version, _ = audit_file(path)
    assert hashlib.sha256(path.read_bytes()).hexdigest() == before
    codes = {(f.severity, f.code) for f in findings}
    assert ("error", "duplicate_id") in codes
    assert ("security", "unsafe_regex") in codes
    assert ("security", "unsupported_scheme") in codes
    assert ("security", "forbidden_headers") in codes
    assert ("warning", "conflicting_signatures") in codes
    assert ("warning", "duplicate_url_template") in codes
    assert ("warning", "weak_known_coverage") in codes
    assert ("warning", "generic_existence_signature") in codes
    assert ("info", "missing_language") in codes
    assert ("info", "derived_site_id") in codes
    assert version is not None
    order = [f.severity for f in findings]
    assert order == sorted(order, key=["error", "security", "warning", "info"].index)


@pytest.mark.parametrize("content", [b"\xff\xfe", b"[" * 100_000, b"{}"])
def test_audit_of_unusable_files(tmp_path: Path, content: bytes) -> None:
    path = tmp_path / "bad.json"
    path.write_bytes(content)
    findings, _, _ = audit_file(path)
    assert findings[0].severity == "error"


def test_corpus_audit_flags_its_deliberately_weak_sites() -> None:
    docs = [s.model_dump(mode="json", exclude_none=True) for s in CORPUS.sites]
    findings = audit_data({"sites": docs})
    assert not [f for f in findings if f.severity in ("error", "security")]


# --- report -----


def _report(kind: str = "synthetic") -> Any:
    return build_report(
        run(CORPUS),
        CORPUS.sites,
        kind=kind,
        benchmark_version="1",
        corpus_version=CORPUS.version,
        dataset_version="abc",
        dataset_sha256="abc" * 21 + "a",
        evaluated_at=datetime.now(UTC).isoformat(),
    )


def test_report_round_trip_and_format_check(tmp_path: Path) -> None:
    report = _report()
    path = tmp_path / "q.json"
    save_report(report, path)
    assert load_report(path) == report
    data = json.loads(path.read_text(encoding="utf-8"))
    assert data["format"] == QUALITY_REPORT_FORMAT
    assert "<html" not in path.read_text(encoding="utf-8")  # no response bodies in reports
    data["format"] = "username-intel-quality/99"
    path.write_text(json.dumps(data), encoding="utf-8")
    with pytest.raises(ValueError, match="unsupported"):
        load_report(path)


def test_report_marks_thinly_tested_sites_and_never_claims_calibration() -> None:
    report = _report()
    assert "frjournal" in report.insufficiently_tested
    assert "jsonapi" not in report.insufficiently_tested
    diag = {d.site_id: d for d in report.sites}
    assert "no reliability claim" in diag["frjournal"].assessment
    assert diag["weaksite"].false_positives == 1
    assert report.calibration.statistically_justified is False
    assert set(report.per_language) >= {"en", "de", "fr", "es", "nb", "pt", "ru"}


# --- CLI -----


def run_cli(capsys: pytest.CaptureFixture[str], *argv: str) -> tuple[int, str, str]:
    code = cli.main(list(argv))
    out, err = capsys.readouterr()
    return code, out, err


def test_cli_benchmark_audit_and_show(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    out_file = tmp_path / "quality.json"
    code, out, _ = run_cli(capsys, "quality", "benchmark", "--output", str(out_file))
    assert code == 0
    assert "Answered as each case expects: 59/59" in out
    assert "not a calibrated probability" in out
    code, out, _ = run_cli(capsys, "quality", "show", str(out_file))
    assert code == 0
    assert "Per site:" in out
    code, out, _ = run_cli(capsys, "dataset", "audit", "--dataset", "data/sites.json")
    assert code == 0
    assert "error 0, security 0" in out
    bad = write(tmp_path / "bad.json", dataset(site(charset="^(a|b)*$")))
    code, out, _ = run_cli(capsys, "dataset", "audit", "--dataset", str(bad), "--json")
    assert code == 1
    assert any(f["code"] == "unsafe_regex" for f in json.loads(out))


def test_cli_live_requires_explicit_authorization(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    allow = tmp_path / "allow.json"
    allow.write_text(json.dumps(allowlist_doc([{"site_id": "github"}], ["api.github.com"])))
    code, _, err = run_cli(capsys, "quality", "live", "--allowlist", str(allow))
    assert code == 2
    assert "--confirm-authorized" in err


# --- live evaluation (against the local mock server only) -----


def _registry(tmp_path: Path, server: MockServer, policy: UrlPolicy) -> SiteRegistry:
    data = dataset(
        site(
            name="Mock",
            id="mock",
            uri_check=f"https://mock.test:{server.port}/u/{{account}}",
            uri_pretty=None,
            known=["alice"],
        ),
    )
    return SiteRegistry.from_path(write(tmp_path / "live.json", data), policy=policy)


def allowlist_doc(
    sites: list[dict[str, Any]], hosts: list[str], **auth_overrides: Any
) -> dict[str, Any]:
    today = datetime.now(UTC).date()
    authorization = {
        "authorized_by": "site owner (test)",
        "reference": "TEST-1",
        "granted_on": today.isoformat(),
        "expires_on": today.replace(year=today.year + 1).isoformat(),
        "accounts_controlled_by_evaluator": True,
    } | auth_overrides
    return {
        "scope": "unit test against the local mock server",
        "authorization": authorization,
        "approved_hosts": hosts,
        "sites": sites,
    }


def test_allowlist_validation(tmp_path: Path, server: MockServer, policy: UrlPolicy) -> None:
    registry = _registry(tmp_path, server, policy)
    path = tmp_path / "a.json"
    ok = {"site_id": "mock", "exists": ["a"], "missing": ["b"]}
    good = allowlist_doc([ok], ["mock.test"])
    for doc, why in [
        (good | {"scope": "short"}, "invalid"),
        ({k: v for k, v in good.items() if k != "authorization"}, "invalid"),
        (allowlist_doc([ok], ["mock.test"], accounts_controlled_by_evaluator=False), "invalid"),
        (allowlist_doc([ok], ["mock.test"], expires_on="2000-01-01"), "not current"),
        (allowlist_doc([ok], ["mock.test"], granted_on="2999-01-01"), "not current"),
        (allowlist_doc([ok], ["other.test"]), "not in approved_hosts"),
        (allowlist_doc([ok | {"site_id": "nope"}], ["mock.test"]), "not an enabled"),
        (allowlist_doc([{"site_id": "mock", "exists": ["a"]}], ["mock.test"]), "both existing"),
        (allowlist_doc([ok | {"missing": ["a"]}], ["mock.test"]), "both exists and missing"),
        (allowlist_doc([ok | {"exists": list("abcd")}], ["mock.test"]), "invalid"),
    ]:
        path.write_text(json.dumps(doc))
        with pytest.raises(AllowlistError, match=why):
            load_allowlist(path, registry)
    path.write_text(json.dumps(good))
    scope = load_allowlist(path, registry).scope_record()
    assert scope.authorization_reference == "TEST-1"
    assert "site owner" not in scope.model_dump_json()  # the authorizer's name stays in the file


async def test_live_run_stops_at_the_first_block(
    tmp_path: Path, server: MockServer, policy: UrlPolicy, make_fetcher: FetcherFactory
) -> None:
    def route(h: Handler) -> None:
        name = h.path.rsplit("/", 1)[-1]
        if name == "alice":
            h.reply(200, b'{"login": "alice"}', {"Content-Type": "application/json"})
        elif name == "blocked":
            h.reply(403, b"<title>Just a moment...</title>", {"cf-mitigated": "challenge"})
        else:
            h.reply(404, b'{"message": "Not Found"}', {"Content-Type": "application/json"})

    server.routes["/u/*"] = route
    registry = _registry(tmp_path, server, policy)
    path = tmp_path / "a.json"
    sites = [{"site_id": "mock", "exists": ["alice"], "missing": ["blocked", "carol"]}]
    path.write_text(json.dumps(allowlist_doc(sites, ["mock.test"])))
    allowlist = load_allowlist(path, registry)
    fetcher = await make_fetcher(Scheduler(global_limit=1, default_limits=HostLimits(1, 0)))
    result: LiveRun = await run_live(registry, allowlist, fetcher)
    assert [c.outcome for c in result.cases] == [Verdict.FOUND, Verdict.BLOCKED]
    assert result.stopped is not None
    assert "stopped at mock" in result.stopped
    assert server.hits("/u/carol") == 0  # never asked after the block
    assert all("alice" not in c.fixture_id for c in result.cases)  # no usernames in reports
    assert len(result.evaluation_id) == 32


@pytest.mark.parametrize(
    ("replies", "why"),
    [
        ({"bob": (302, {"Location": "/somewhere/else"})}, "unexpected redirect"),
        ({"bob": (503, {}), "carol": (502, {})}, "server errors"),
        ({"bob": (403, {})}, "access denied (HTTP 403)"),  # a plain 403, no WAF markers
    ],
)
async def test_live_run_stops_on_redirects_and_repeated_server_errors(
    tmp_path: Path,
    server: MockServer,
    policy: UrlPolicy,
    make_fetcher: FetcherFactory,
    replies: dict[str, tuple[int, dict[str, str]]],
    why: str,
) -> None:
    def route(h: Handler) -> None:
        name = h.path.rsplit("/", 1)[-1]
        if name in replies:
            status, headers = replies[name]
            h.reply(status, b"", headers)
        elif name == "alice":
            h.reply(200, b'{"login": "alice"}', {"Content-Type": "application/json"})
        else:
            h.reply(404, b'{"message": "Not Found"}', {"Content-Type": "application/json"})

    server.routes["/u/*"] = route
    registry = _registry(tmp_path, server, policy)
    path = tmp_path / "a.json"
    sites = [{"site_id": "mock", "exists": ["alice", "bob"], "missing": ["carol", "dave"]}]
    path.write_text(json.dumps(allowlist_doc(sites, ["mock.test"])))
    fetcher = await make_fetcher(Scheduler(global_limit=1, default_limits=HostLimits(1, 0)))
    result = await run_live(registry, load_allowlist(path, registry), fetcher)
    assert result.stopped is not None
    assert why in result.stopped
    assert server.hits("/u/dave") == 0


def test_live_report_records_scope_and_stop_without_names() -> None:
    from username_intel.evaluation.models import LiveScope
    from username_intel.evaluation.report import summary

    scope = LiveScope(
        statement="approved scope",
        authorization_reference="TICKET-9",
        granted_on="2026-12-01",
        expires_on="2026-12-31",
        approved_hosts=["api.github.com"],
        site_ids=["github"],
    )
    report = _live_report("github").model_copy(
        update={"evaluation_id": "e" * 32, "scope": scope, "stopped": True, "stop_reason": "x"}
    )
    text = summary(report)
    assert "Evaluation ID: " + "e" * 32 in text
    assert "TICKET-9" in text
    assert "api.github.com" in text
    assert "STOPPED EARLY: x" in text


# --- the corpus served over HTTPS through the real transport -----


def _serve(server: MockServer, fixture: Fixture, name: str) -> None:
    for hop in [*fixture.responses, *(fixture.control or [])]:
        body = hop.body  # {account} becomes the requested name at serve time, as in the replay

        def route(h: Handler, hop: Any = hop, body: str = body) -> None:
            requested = h.path.split("?")[0].rsplit("/", 1)[-1]
            h.reply(hop.status, body.replace("{account}", requested).encode(), hop.headers)

        if CONTROL_NAME in hop.path:  # the control name is random at run time
            server.routes[f"/{fixture.site_id}/*"] = route
        else:
            server.routes[hop.path.split("?")[0]] = route


@pytest.mark.parametrize("which", ["original", "holdout"])
async def test_https_served_corpus_matches_the_replay(
    server: MockServer, make_fetcher: FetcherFactory, which: str
) -> None:
    corpus = CORPUS if which == "original" else HOLDOUT
    sites = {s.id: s for s in corpus.sites}
    fetcher = await make_fetcher(max_attempts=1)  # 429 is answered, not retried for minutes
    checked = 0
    for fixture in corpus.fixtures:
        if fixture.replay_only:
            continue
        server.reset()
        site_def: Site = sites[fixture.site_id]
        host = "bench.test" if which == "original" else "holdout.test"
        live_site = site_def.model_copy(
            update={
                "uri_check": site_def.uri_check.replace(
                    f"https://{host}", f"https://mock.test:{server.port}"
                )
            }
        )
        expected = replay(site_def, fixture).outcome
        _serve(server, fixture, fixture.username)
        result = await check_site(
            live_site, fixture.username, fetcher, job="eq", with_control=fixture.control is not None
        )
        assert result.verdict is expected, fixture.id
        checked += 1
    assert checked >= 50


# --- holdout corpus (Phase 9) ------------------------------------------------


def test_holdout_is_separate_from_the_original_corpus() -> None:
    assert HOLDOUT.version != CORPUS.version
    assert not {f.id for f in HOLDOUT.fixtures} & {f.id for f in CORPUS.fixtures}
    assert not {s.id for s in HOLDOUT.sites} & {s.id for s in CORPUS.sites}
    assert all("holdout.test" in s.uri_check for s in HOLDOUT.sites)


def test_holdout_disagreements_are_exactly_the_documented_findings() -> None:
    """Labels were fixed before the first run. A new disagreement, or a documented one that
    changes, fails here and needs a reviewed decision (never a silent relabel)."""
    got = {c.fixture_id: c.outcome.value for c in run(HOLDOUT) if not c.matches_expected}
    assert got == KNOWN_DISAGREEMENTS


def test_the_baseline_update_only_resolves_documented_first_run_findings() -> None:
    assert set(RESOLVED_FINDINGS) <= set(FIRST_RUN_DISAGREEMENTS)
    assert KNOWN_DISAGREEMENTS == {"h-dynamic-sidebar-conflict": "found"}  # DET-4, kept
    evidence = Path("docs/evidence/holdout-1-first-run.txt").read_text(encoding="utf-8")
    assert all(case_id in evidence for case_id in FIRST_RUN_DISAGREEMENTS)


# Changing a label (truth or expected verdict) changes these digests: the edit then shows up in
# review as a change here, with a reason, never as a silent relabel.
LABEL_DIGESTS = {
    "1": "147cb6d0cc3bc518ef17a550a54b3ed2fc52bef96c69971829c4ecde9bf0a4cd",
    "holdout-1": "b12dbd64d375947c711216ff02f6cc8ed19cc1b77fa06ca4379558af646ae69e",
}


@pytest.mark.parametrize("corpus", [CORPUS, HOLDOUT], ids=["original", "holdout"])
def test_corpus_labels_are_frozen(corpus: Any) -> None:
    assert label_digest(corpus) == LABEL_DIGESTS[corpus.version]


def test_holdout_covers_every_implemented_language() -> None:
    from username_intel.engine.soft404 import PHRASES

    scenarios = {f.scenario for f in HOLDOUT.fixtures}
    for lang in PHRASES:
        for variant in ("found", "canonical", "case", "punctuation", "trap"):
            assert f"lang_{lang}_{variant}" in scenarios, (lang, variant)
    for needed in (
        "undeclared_language",
        "unsupported_language",
        "language_scope",
        "malformed_json",
        "binary_garbage",
        "catch_all",
        "private_profile",
        "generic_profile_page",
        "redirect_chain",
        "login_wall",
        "waf_captcha",
        "rate_limited",
        "conflicting_signatures",
        "dynamic_template",
        "transport_error",
    ):
        assert needed in scenarios, needed


def test_metrics_carry_wilson_intervals_and_error_rates() -> None:
    m = compute(run(HOLDOUT))
    assert m.false_positive_rate is not None
    assert m.false_negative_rate is not None
    for name in ("precision", "recall", "false_positive_rate", "unknown_rate"):
        low, high = m.intervals[name] or (2.0, -1.0)
        assert 0.0 <= low <= high <= 1.0


def test_cli_holdout_benchmark(capsys: pytest.CaptureFixture[str]) -> None:
    code, out, _ = run_cli(capsys, "quality", "benchmark", "--corpus", "holdout")
    assert code == 0
    assert "Known holdout disagreements" in out
    assert "holdout-1" in out


# --- compatibility: old reports and pre-Phase-8 rows ------------------------


async def test_scan_reports_without_explanations_still_load(api: Api, tmp_path: Path) -> None:
    created = await api.create(ALICE, usernames=["alice"])
    job_id = created.json()["id"]
    await api.finish("alice", job_id)
    exported = await api.client.get(
        f"/api/v1/jobs/{job_id}/export?format=json", headers=auth(ALICE)
    )
    doc = exported.json()
    assert all(r["explanation"] for r in doc["results"])
    for row in doc["results"]:  # what a report written before Phase 8 looks like
        del row["explanation"]
    path = tmp_path / "old.json"
    path.write_text(json.dumps(doc), encoding="utf-8")
    report: ScanReport = load_scan_report(path)
    assert report.results
    assert all(r.explanation is None for r in report.results)


async def test_v2_rows_survive_the_v3_migration(tmp_path: Path) -> None:
    path = tmp_path / "v2.db"
    async with aiosqlite.connect(path, isolation_level=None) as conn:
        await apply_migrations(conn, target=2)
        cols = [r[1] for r in await conn.execute_fetchall("PRAGMA table_info(results)")]
        assert "explanation_json" not in cols
    db = await Database.open(path)
    try:
        cols = [r[1] for r in await db.fetchall("PRAGMA table_info(results)")]
        assert "explanation_json" in cols
        assert (await db.fetchone("PRAGMA user_version"))[0] == 3  # type: ignore[index]
    finally:
        await db.close()


async def test_api_results_carry_explanations(api: Api) -> None:
    created = await api.create(ALICE, usernames=["alice"])
    job_id = created.json()["id"]
    await api.finish("alice", job_id)
    items = (await api.client.get(f"/api/v1/jobs/{job_id}/results", headers=auth(ALICE))).json()[
        "items"
    ]
    assert items
    for item in items:
        assert item["explanation"]["rule"]
        assert "<" not in json.dumps(item["explanation"])  # never response bodies
    found = [i for i in items if i["verdict"] == "found"]
    assert found
    assert found[0]["explanation"]["rule"] == "status_and_existence_signature"
    assert found[0]["explanation"]["decisive"]


# --- dataset readiness (Phase 9) ---------------------------------------------


def _live_report(
    site_id: str,
    *,
    fp: int = 0,
    exists: int = 2,
    missing: int = 2,
    dataset_path: Path = Path("data/sites.json"),
) -> Any:

    cases = [
        CaseResult(
            fixture_id=f"live:{site_id}:e:{i}",
            site_id=site_id,
            category="coding",
            language="en",
            scenario="live_exists",
            truth=Truth.EXISTS,
            expected=Verdict.FOUND,
            verdict=Verdict.FOUND,
            confidence=0.9,
            confidence_level="high",
            rule="r",
            decisive_signal="x",
            signals=[],
        )
        for i in range(exists)
    ] + [
        CaseResult(
            fixture_id=f"live:{site_id}:m:{i}",
            site_id=site_id,
            category="coding",
            language="en",
            scenario="live_missing",
            truth=Truth.MISSING,
            expected=Verdict.NOT_FOUND,
            verdict=Verdict.FOUND if i < fp else Verdict.NOT_FOUND,
            confidence=0.9,
            confidence_level="high",
            rule="r",
            decisive_signal="x",
            signals=[],
        )
        for i in range(missing)
    ]
    registry = SiteRegistry.from_path(dataset_path)
    return build_report(
        cases,
        [registry.get(site_id).site],
        kind="live",
        benchmark_version="1",
        corpus_version="live allowlist: test",
        dataset_version=registry.version,
        dataset_sha256=registry.sha256,
        evaluated_at="2026-11-30T00:00:00+00:00",
    )


def test_readiness_never_calls_a_site_verified_without_live_evidence() -> None:
    from username_intel.evaluation.readiness import assess

    rows = assess(Path("data/sites.json"))
    assert [r.status for r in rows] == ["unverified"]
    assert rows[0].reliability_evidence.startswith("none")
    assert rows[0].missing_test_accounts == 0
    synthetic = _report()  # a synthetic benchmark is not live evidence
    assert assess(Path("data/sites.json"), synthetic)[0].status == "unverified"


def _complete_site(tmp_path: Path, **overrides: Any) -> Path:
    fields: dict[str, Any] = {
        "id": "mock",
        "name": "Mock",
        "languages": ["en"],
        "known": ["alice", "bob"],
        "missing_test": ["zz-missing-1", "zz-missing-2"],
    } | overrides
    return write(tmp_path / "complete.json", dataset(site(**fields)))


def test_readiness_needs_complete_metadata_and_clean_live_cases_for_verified(
    tmp_path: Path,
) -> None:
    from username_intel.evaluation.readiness import assess

    path = _complete_site(tmp_path)
    assert assess(path)[0].status == "unverified"  # complete metadata, no live evidence
    assert assess(path, _live_report("mock", dataset_path=path))[0].status == "verified"
    assert assess(path, _live_report("mock", fp=1, dataset_path=path))[0].status == "unverified"
    thin = _live_report("mock", exists=1, missing=1, dataset_path=path)
    assert assess(path, thin)[0].status == "unverified"
    # the bundled GitHub site lacks missing_test accounts: a clean live run alone isn't enough
    (row,) = assess(Path("data/sites.json"), _live_report("github"))
    assert row.status == "unverified"
    assert row.verification_gaps == ["fewer than 2 missing_test accounts"]


@pytest.mark.parametrize(
    ("overrides", "gap"),
    [
        ({"id": None}, "no explicit stable id"),
        ({"languages": None}, "no declared languages"),
        ({"missing_test": ["zz-missing-1"]}, "fewer than 2 missing_test accounts"),
    ],
)
def test_each_missing_piece_of_metadata_blocks_verified(
    tmp_path: Path, overrides: dict[str, Any], gap: str
) -> None:
    from username_intel.evaluation.readiness import assess

    path = _complete_site(tmp_path, **{k: v for k, v in overrides.items() if v is not None})
    if None in overrides.values():
        doc = json.loads(path.read_text(encoding="utf-8"))
        for key, value in overrides.items():
            if value is None:
                doc["sites"][0].pop(key, None)
        path.write_text(json.dumps(doc), encoding="utf-8")
    (row,) = assess(path, _live_report("mock", dataset_path=path))  # "Mock" derives "mock"
    assert row.status == "unverified"
    assert gap in row.verification_gaps


def test_self_reported_status_never_raises_readiness(tmp_path: Path) -> None:
    from username_intel.evaluation.readiness import assess

    path = _complete_site(tmp_path, status="ok", last_verified="2026-11-01", verified_by="someone")
    (row,) = assess(path)
    assert row.status == "unverified"
    assert row.last_verified == "2026-11-01"  # shown, but not evidence


def test_a_live_report_for_another_dataset_version_is_ignored(tmp_path: Path) -> None:
    from username_intel.evaluation.readiness import assess_dataset

    path = _complete_site(tmp_path)
    stale = _live_report("mock", dataset_path=path)
    changed = _complete_site(tmp_path, known=["alice", "bob", "carol"])  # same file, edited
    report = assess_dataset(changed, stale)
    assert report.live_report is None
    assert report.live_report_ignored is not None
    assert "not this one" in report.live_report_ignored
    assert report.sites[0].status == "unverified"


def test_readiness_totals() -> None:
    from username_intel.evaluation.readiness import assess_dataset

    report = assess_dataset(Path("data/sites.json"))
    assert report.totals["total"] == report.totals["enabled"] == 1
    assert report.totals["unverified"] == 1
    assert report.totals["verified"] == 0
    assert report.totals["missing_explicit_id"] == report.totals["missing_languages"] == 0
    assert report.totals["fewer_than_2_missing_test_accounts"] == 1
    assert report.totals["missing_live_evidence"] == 1


def test_readiness_never_promotes_warnings(tmp_path: Path) -> None:
    from username_intel.evaluation.readiness import assess

    path = write(tmp_path / "s.json", dataset(site(name="Thin", known=["only"])))
    (row,) = assess(path)
    assert row.status == "needs_work"
    bad = write(tmp_path / "b.json", dataset(site(charset="^(a+)+$", known=["aa"])))
    assert assess(bad) == []  # the dataset is refused: nothing is ready
    from username_intel.evaluation.readiness import assess_dataset

    refused = assess_dataset(bad)
    assert refused.refused
    assert refused.totals["rejected"] == 1
    assert refused.totals["total"] == 1


def test_cli_readiness(capsys: pytest.CaptureFixture[str], tmp_path: Path) -> None:
    code, out, _ = run_cli(capsys, "dataset", "readiness", "--dataset", "data/sites.json")
    assert code == 0
    assert "unverified 1" in out
    assert "gaps: fewer than 2 missing_test accounts; no authorized live evaluation" in out
    synthetic = tmp_path / "synthetic.json"
    save_report(_report(), synthetic)
    code, _, err = run_cli(capsys, "dataset", "readiness", "--live-report", str(synthetic))
    assert code == 1
    assert "must be a live" in err
