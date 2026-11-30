"""Phase 8 detection changes, one test per documented defect (see evaluation/corpus.py)."""

import time
from typing import Any

import httpx
import pytest

from username_intel.engine.common import HttpResponse, SignalKind, Verdict
from username_intel.engine.confidence import score
from username_intel.engine.detection import DecisionRule, detect, json_depth, response_fingerprint
from username_intel.engine.soft404 import find_phrase, phrases_for

from test_detection import HTML, JSON, URL, kinds, outcome, resp, site

K = SignalKind


def html_site(**overrides: Any) -> Any:
    return site(e_string='<div class="profile">', m_string="", **overrides)


# --- D1: whole-word phrases, no bare "404" substring ------------------------------------------


@pytest.mark.parametrize("title", ["alice — Studio 4040", "Room 1404", "Top 404s of the week"])
def test_digits_containing_404_are_not_a_not_found_page(title: str) -> None:
    r = detect(html_site(), "alice", outcome(resp(200, f"<title>{title}</title>", HTML)))
    assert K.SOFT_404 not in kinds(r)
    assert r.verdict is Verdict.UNKNOWN  # before Phase 8: not_found (a false negative)


@pytest.mark.parametrize("title", ["404", "Error 404 | Site", "404 Not Found", "Page not found"])
def test_real_not_found_titles_still_count(title: str) -> None:
    r = detect(html_site(), "alice", outcome(resp(200, f"<title>{title}</title>", HTML)))
    assert r.verdict is Verdict.NOT_FOUND
    assert r.rule is DecisionRule.SOFT_NOT_FOUND


def test_phrases_match_whole_words_only() -> None:
    phrases = phrases_for(["en"])
    assert find_phrase("User not found", phrases, "alice") is not None
    assert find_phrase("Notfoundland tours", phrases, "alice") is None
    assert find_phrase("NOT   FOUND", phrases, "alice") == "not found"


# --- D6: languages come from dataset metadata -------------------------------------------------


@pytest.mark.parametrize(
    ("languages", "title", "found"),
    [
        (["de"], "Seite nicht gefunden", True),
        (["fr"], "Page introuvable", True),
        (["es"], "Página no encontrada", True),
        (["pt-BR"], "Página não encontrada", True),  # primary subtag selects "pt"
        (["nb", "en"], "Siden finnes ikke", True),
        (["ru"], "Страница не найдена", True),
        (None, "Seite nicht gefunden", False),  # no metadata: English only
        (["de"], "Not found", False),  # English phrase on a German-only site
        (["xx"], "Page not found", False),  # unknown language: no collection at all
    ],
)
def test_phrase_collections_follow_declared_languages(
    languages: list[str] | None, title: str, found: bool
) -> None:
    s = html_site(languages=languages) if languages else html_site()
    r = detect(s, "alice", outcome(resp(200, f"<title>{title}</title>", HTML)))
    assert (K.SOFT_404 in kinds(r)) is found


def test_a_phrase_that_is_part_of_the_username_is_ignored() -> None:
    s = html_site(languages=["de"])
    r = detect(s, "nichtgefunden", outcome(resp(200, "<title>nichtgefunden</title>", HTML)))
    assert K.SOFT_404 not in kinds(r)


# --- site-specific soft-404 metadata ----------------------------------------------------------


def test_site_titles_are_matched_literally_never_as_regex() -> None:
    s = html_site(soft_404={"titles": ["gone (a.b)"]})
    hit = detect(s, "alice", outcome(resp(200, "<title>Gone (a.b) sorry</title>", HTML)))
    assert hit.verdict is Verdict.NOT_FOUND
    assert K.SOFT_404_SITE in kinds(hit)
    miss = detect(s, "alice", outcome(resp(200, "<title>Gone (axb) sorry</title>", HTML)))
    assert K.SOFT_404_SITE not in kinds(miss)


def test_site_redirect_and_canonical_paths() -> None:
    s = html_site(soft_404={"redirect_paths": ["/explore"], "canonical_paths": ["/missing"]})
    chain = (
        resp(302, "", {"Location": "/explore?from=alice"}),
        resp(200, "<title>Explore</title>", HTML, url="https://site.test/explore?from=x"),
    )
    assert detect(s, "alice", outcome(*chain)).verdict is Verdict.NOT_FOUND
    canonical = '<link rel="canonical" href="https://site.test/missing/page"><title>x</title>'
    r = detect(s, "alice", outcome(resp(200, canonical, HTML)))
    assert r.verdict is Verdict.NOT_FOUND
    assert K.SOFT_404_SITE in kinds(r)


def test_site_fingerprint_survives_volatile_content() -> None:
    page = "<title>Browse · req {rid}</title><p>uploads at {ts}</p>"
    first = resp(200, page.format(rid="9f86d081884c7d65", ts="10:00:01"), HTML)
    digest = response_fingerprint(first, "alice").digest
    s = html_site(soft_404={"fingerprints": [digest]})
    later = resp(200, page.format(rid="3c59dc048e885024", ts="23:59:59"), HTML, url=URL)
    r = detect(s, "alice", outcome(later))
    assert K.SOFT_404_SITE in kinds(r)
    assert r.verdict is Verdict.NOT_FOUND


def test_site_signature_conflicting_with_profile_signature_is_unknown() -> None:
    s = html_site(soft_404={"titles": ["went missing"]})
    body = '<title>went missing</title><div class="profile">alice</div>'
    assert detect(s, "alice", outcome(resp(200, body, HTML))).verdict is Verdict.UNKNOWN


# --- D2/D3: redirects -------------------------------------------------------------------------


def test_redirect_to_numeric_profile_with_signature_is_found_with_lower_confidence() -> None:
    chain = (
        resp(301, "", {"Location": "/users/48213"}),
        resp(200, '{"login": "Alice"}', JSON, url="https://site.test/users/48213"),
    )
    r = detect(site(), "alice", outcome(*chain))
    assert r.verdict is Verdict.FOUND  # before Phase 8: unknown (conflict)
    assert K.REDIRECT_ELSEWHERE in kinds(r)
    direct = detect(site(), "alice", outcome(resp(200, '{"login": "alice"}', JSON)))
    assert score(r.verdict, r.signals).score < score(direct.verdict, direct.signals).score


def test_redirect_elsewhere_without_signature_is_unknown_not_missing() -> None:
    chain = (
        resp(302, "", {"Location": "/all-users"}),
        resp(200, "<title>Users</title>", HTML, url="https://site.test/all-users"),
    )
    r = detect(html_site(), "alice", outcome(*chain))
    assert r.verdict is Verdict.UNKNOWN  # before Phase 8: not_found
    assert r.rule is DecisionRule.REDIRECTED_ELSEWHERE


def test_unfollowed_offsite_redirect_is_never_evidence_of_absence() -> None:
    r = detect(
        site(),
        "alice",
        outcome(
            resp(302, "", {"Location": "https://elsewhere.test/x"}),
            redirect_rejected="https://elsewhere.test/x: not allowlisted",
        ),
    )
    assert r.verdict is Verdict.UNKNOWN  # before Phase 8: not_found
    assert r.rule is DecisionRule.REDIRECT_NOT_FOLLOWED
    assert K.REDIRECT_AWAY not in kinds(r)


# --- D5: volatile tokens don't hide a catch-all page --------------------------------------------


def test_catch_all_page_with_nonces_is_still_generic() -> None:
    s = html_site()
    page = '<title>App</title><div class="profile"></div><!-- nonce {n} at {t} -->'
    found = resp(200, page.format(n="5c1d2e", t="1764500000"), HTML)
    control = resp(200, page.format(n="77ab90", t="1764500001"), HTML)
    r = detect(s, "alice", outcome(found), outcome(control), "zqcontrol")
    assert r.verdict is Verdict.UNKNOWN  # before Phase 8: found (a false positive)
    assert r.rule is DecisionRule.SAME_AS_RANDOM_USERNAME


# --- D4: JSON depth and bounded text --------------------------------------------------------------


def test_json_depth_ignores_brackets_in_strings() -> None:
    assert json_depth('{"a": [1, {"b": "]]]]"}]}') == 3
    assert json_depth('"[[[["') == 0
    assert json_depth("[" * 100 + "]" * 100) == 100


def test_pathologically_nested_json_does_not_crash() -> None:
    body = "[" * 200_000 + "]" * 200_000
    start = time.perf_counter()
    r = detect(site(), "alice", outcome(resp(200, body, JSON)))
    assert time.perf_counter() - start < 2
    assert r.verdict is Verdict.UNKNOWN  # before Phase 8: RecursionError -> internal error


def test_shallow_json_is_still_parsed_structurally() -> None:
    body = '{"a": {"b": {"c": {"login": "alice"}}}}'
    r = detect(site(), "alice", outcome(resp(200, body, JSON)))
    assert K.E_STRING_JSON in kinds(r)


def test_huge_titles_are_capped() -> None:
    body = "<title>" + "x" * 500_000 + " page not found</title>"
    r = detect(html_site(), "alice", outcome(resp(200, body, HTML)))
    assert K.SOFT_404 not in kinds(r)  # the phrase lies beyond the cap: not even looked at


# --- explainability ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("response", "rule"),
    [
        (resp(200, '{"login": "alice"}', JSON), DecisionRule.EXISTENCE_SIGNATURE),
        (resp(404, "Not Found", HTML), DecisionRule.MISSING_SIGNATURE),
        (resp(429, "", {}), DecisionRule.ACCESS_BLOCKED),
        (resp(418, "", {}), DecisionRule.NO_RULE_MATCHED),
    ],
)
def test_every_detection_names_its_rule(response: HttpResponse, rule: DecisionRule) -> None:
    assert detect(site(), "alice", outcome(response)).rule is rule


def test_fingerprint_hides_usernames_and_queries() -> None:
    r = HttpResponse(
        "https://site.test/u/alice?token=secret#frag",
        200,
        httpx.Headers(HTML),
        b"<title>alice's profile</title><h1>alice</h1>",
    )
    fp = response_fingerprint(r, "alice")
    features = (fp.title, fp.heading, fp.final_path, fp.canonical_path)
    assert all("alice" not in f for f in features)
    assert "secret" not in repr(fp)
    assert fp.final_path == "/u/{account}"
    other = HttpResponse(
        "https://site.test/u/bob",
        200,
        httpx.Headers(HTML),
        b"<title>bob's profile</title><h1>bob</h1>",
    )
    assert response_fingerprint(other, "bob").digest == fp.digest  # same kind of page


def test_evidence_never_keeps_query_strings() -> None:
    login = detect(site(), "alice", outcome(resp(302, "", {"Location": "/login?next=/u/alice"})))
    assert login.verdict is Verdict.BLOCKED
    assert "?" not in login.reason
    assert "next=" not in login.reason
    chain = (
        resp(302, "", {"Location": "/search?q=x&session=abc"}),
        resp(200, "<title>Search</title>", HTML, url="https://site.test/search?q=x&session=abc"),
    )
    r = detect(site(), "alice", outcome(*chain))
    assert all("session" not in s.detail for s in r.signals)
