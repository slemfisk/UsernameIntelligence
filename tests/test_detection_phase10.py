"""Phase 10 detection changes: DET-3 (response integrity), DET-4 (evidence hierarchy, behaviour
kept), DET-5 (title segments, accent-insensitive phrases). One test per documented behaviour."""

from typing import Any

import httpx
import pytest

from username_intel.engine.common import HttpResponse, SignalKind, Verdict
from username_intel.engine.confidence import score
from username_intel.engine.detection import DecisionRule, detect
from username_intel.engine.soft404 import exact_title, find_phrase, phrases_for

from test_detection import HTML, JSON, URL, kinds, outcome, resp, site

K, R = SignalKind, DecisionRule


def raw(status: int, body: bytes, headers: dict[str, str]) -> HttpResponse:
    return HttpResponse(URL, status, httpx.Headers(headers), body)


def html_site(**overrides: Any) -> Any:
    return site(e_string='<div class="profile">', m_string="", **overrides)


# --- DET-3: response integrity before any verdict ---------------------------------------------


@pytest.mark.parametrize(
    ("body", "rule"),
    [
        ('{"login": "alice", "na', R.RESPONSE_TRUNCATED),  # marker present, document cut off
        ('{"login": "alice", "bio": "alice', R.RESPONSE_TRUNCATED),  # the username, cut off
        ('{"user": {"login": "alice", "repos": [1, 2', R.RESPONSE_TRUNCATED),  # nested
        ('{"user": {"login": "alice"}', R.RESPONSE_TRUNCATED),  # one closing brace missing
        ('{"login": "alice",, "followers": 10}', R.RESPONSE_INVALID),  # convincing, broken
        ('{"login": "alice"} trailing', R.RESPONSE_INVALID),
        ("", R.RESPONSE_TRUNCATED),  # 2xx with an empty JSON body
        ("[" * 100 + "]" * 100, R.RESPONSE_INVALID),  # deeper than the parser allows
    ],
)
def test_broken_json_is_unknown_whatever_it_contains(body: str, rule: DecisionRule) -> None:
    r = detect(site(), "alice", outcome(resp(200, body, JSON)))
    assert r.verdict is Verdict.UNKNOWN  # before Phase 10: "found" via the substring fallback
    assert r.rule is rule
    assert score(r.verdict, r.signals).score == 0.0


def test_the_same_profile_data_as_valid_json_is_found() -> None:
    r = detect(site(), "alice", outcome(resp(200, '{"login": "alice", "followers": 10}', JSON)))
    assert r.verdict is Verdict.FOUND
    assert K.E_STRING_JSON in kinds(r)


def test_mis_encoded_json_is_invalid() -> None:
    body = '{"login": "alice"}'.encode("utf-16")  # declared JSON, not decodable as UTF-8 JSON
    r = detect(site(), "alice", outcome(raw(200, body, JSON)))
    assert (r.verdict, r.rule) == (Verdict.UNKNOWN, R.RESPONSE_INVALID)


def test_a_byte_order_mark_does_not_break_valid_json() -> None:
    body = b"\xef\xbb\xbf" + b'{"login": "alice"}'
    r = detect(site(), "alice", outcome(raw(200, body, JSON)))
    assert r.verdict is Verdict.FOUND


def test_valid_json_without_the_expected_field_is_not_found_or_unknown_never_found() -> None:
    r = detect(site(), "alice", outcome(resp(200, '{"name": "alice"}', JSON)))
    assert r.verdict is Verdict.UNKNOWN
    assert r.rule is R.NO_RULE_MATCHED


def test_valid_json_not_found_answers_are_unchanged() -> None:
    r = detect(site(), "alice", outcome(resp(404, '{"message": "Not Found"}', JSON)))
    assert (r.verdict, r.rule) == (Verdict.NOT_FOUND, R.MISSING_SIGNATURE)


def test_an_empty_error_body_is_not_an_integrity_failure() -> None:
    """A 404 with no body is a normal API answer; only a 2xx promises a document."""
    status_only = site(e_string="", m_string="")
    r = detect(status_only, "alice", outcome(resp(404, "", JSON)))
    assert r.verdict is Verdict.NOT_FOUND


def test_access_control_still_wins_over_integrity() -> None:
    r = detect(site(), "alice", outcome(resp(429, '{"message": "slow', JSON)))
    assert r.verdict is Verdict.BLOCKED


def test_html_and_text_bodies_are_not_held_to_json_rules() -> None:
    r = detect(html_site(), "alice", outcome(resp(200, '<div class="profile">alice', HTML)))
    assert r.verdict is Verdict.FOUND  # unclosed HTML is normal; only JSON is checked
    valid_json_as_html = resp(200, '{"login": "alice"}', HTML)
    assert detect(site(), "alice", outcome(valid_json_as_html)).verdict is Verdict.FOUND


# --- DET-4: weak text never overrides stronger contradicting evidence -------------------------


def _profile(extra: str) -> HttpResponse:
    return resp(200, f'<title>alice</title><div class="profile">alice</div>{extra}', HTML)


def test_misleading_not_found_text_on_a_profile_only_lowers_confidence() -> None:
    """Kept behaviour (DET-4): status (discriminating) + structural signature outrank a body
    substring at the wrong status; the substring is recorded and contradicts."""
    s = site(e_string='<div class="profile">', m_string="No such user")
    plain = detect(s, "alice", outcome(_profile("")))
    sidebar = detect(s, "alice", outcome(_profile("<aside>No such user: bob</aside>")))
    assert plain.verdict is sidebar.verdict is Verdict.FOUND
    assert K.M_STRING_TEXT in kinds(sidebar)
    assert score(sidebar.verdict, sidebar.signals).score < score(plain.verdict, plain.signals).score


def test_a_genuine_not_found_page_is_still_not_found() -> None:
    s = site(e_string='<div class="profile">', m_string="No such user")
    r = detect(s, "alice", outcome(resp(404, "<p>No such user</p>", HTML)))
    assert r.verdict is Verdict.NOT_FOUND


def test_a_not_found_title_on_a_profile_is_a_conflict() -> None:
    r = detect(
        html_site(),
        "alice",
        outcome(resp(200, '<title>Page not found</title><div class="profile">', HTML)),
    )
    assert (r.verdict, r.rule) == (Verdict.UNKNOWN, R.CONFLICTING_SIGNALS)


def test_localized_not_found_text_in_the_body_is_not_a_title_signal() -> None:
    s = html_site(languages=["de"])
    r = detect(s, "alice", outcome(_profile("<p>Beitrag nicht gefunden</p>")))
    assert r.verdict is Verdict.FOUND
    assert K.SOFT_404 not in kinds(r)


# --- DET-5: titles like "404 | Site", accent-insensitive phrases ------------------------------


@pytest.mark.parametrize(
    "title", ["404 | Site", "Site - 404", "404 · Site", "404 — Site", "404 : Site"]
)
def test_404_as_a_whole_title_segment(title: str) -> None:
    r = detect(html_site(), "bob", outcome(resp(200, f"<title>{title}</title>", HTML)))
    assert (r.verdict, r.rule) == (Verdict.NOT_FOUND, R.SOFT_NOT_FOUND)


@pytest.mark.parametrize(
    ("title", "user"),
    [
        ("Studio 404 | Site", "bob"),  # 404 inside a segment
        ("404-Site", "bob"),  # no spaced separator
        ("Room 1404 | Site", "bob"),
        ("404 | Site", "user404"),  # the username itself contains 404
    ],
)
def test_404_segment_traps(title: str, user: str) -> None:
    assert exact_title(title, user) is None


@pytest.mark.parametrize(
    ("lang", "title"),
    [
        ("fr", "Page non trouvee"),
        ("fr", "PAGE NON TROUVEE !"),
        ("fr", "Page non trouvée"),
        ("pt", "Pagina nao encontrada"),
        ("pt", "Erro: PAGINA NAO ENCONTRADA."),
        ("pt", "Página não encontrada"),
        ("es", "Pagina no encontrada"),
        ("es", "¡Página no encontrada!"),
    ],
)
def test_accent_insensitive_phrases(lang: str, title: str) -> None:
    assert find_phrase(title, phrases_for([lang]), "alice") is not None
    r = detect(
        html_site(languages=[lang]), "alice", outcome(resp(200, f"<title>{title}</title>", HTML))
    )
    assert r.verdict is Verdict.NOT_FOUND


@pytest.mark.parametrize(
    ("lang", "title"),
    [
        ("fr", "Trouvee: la page de alice"),  # look-alike profile titles
        ("pt", "Encontrada nova musica - perfil"),
        ("es", "Encontrado: perfil de alice"),
        ("de", "Page non trouvee"),  # French phrase on a German-only site
        ("fr", "Pagina nao encontrada"),  # Portuguese phrase on a French-only site
    ],
)
def test_unaccented_matching_keeps_language_scope_and_traps(lang: str, title: str) -> None:
    assert find_phrase(title, phrases_for([lang]), "alice") is None


def test_accent_folding_also_protects_the_username() -> None:
    assert find_phrase("Profil introuvable", phrases_for(["fr"]), "Introuvablé") is None
