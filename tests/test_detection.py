from typing import Any

import httpx
import pytest

from username_intel.engine.builder import PreparedRequest
from username_intel.engine.common import HttpResponse, SignalKind, Verdict
from username_intel.engine.detection import detect
from username_intel.engine.transport import ErrorKind, FetchOutcome, TransportError
from username_intel.models import Site

from factories import site_model

K = SignalKind
URL = "https://site.test/u/alice"
REQUEST = PreparedRequest(
    site_name="t",
    method="GET",
    url=URL,
    host="site.test",
    headers=(),
    body=None,
    allowed_hosts=frozenset({"site.test"}),
    stop_statuses=frozenset(),
    limits=None,
)
JSON = {"Content-Type": "application/json"}
HTML = {"Content-Type": "text/html; charset=utf-8"}


def resp(
    status: int, body: str = "", headers: dict[str, str] | None = None, url: str = URL
) -> HttpResponse:
    return HttpResponse(url, status, httpx.Headers(headers or {}), body.encode())


def outcome(*responses: HttpResponse, **kw: Any) -> FetchOutcome:
    return FetchOutcome(REQUEST, responses, attempts=1, **kw)


def site(**overrides: Any) -> Site:
    base: dict[str, Any] = {
        "uri_check": "https://site.test/u/{account}",
        "uri_pretty": None,
        "e_code": 200,
        "e_string": '"login":',
        "m_code": 404,
        "m_string": "Not Found",
    }
    return site_model(**(base | overrides))


def kinds(result: Any) -> set[SignalKind]:
    return {s.kind for s in result.signals}


# --- JSON ----------------------------------------------------------------------------------------


def test_json_positive_structural() -> None:
    r = detect(site(), "alice", outcome(resp(200, '{"login": "alice", "id": 1}', JSON)))
    assert r.verdict is Verdict.FOUND
    assert {K.STATUS_EXISTS, K.E_STRING_JSON} <= kinds(r)


def test_json_structural_tolerates_formatting() -> None:
    s = site(e_string='"type":"User"')
    r = detect(s, "alice", outcome(resp(200, '{\n  "type" : "User"\n}', JSON)))
    assert r.verdict is Verdict.FOUND
    assert K.E_STRING_JSON in kinds(r)


def test_json_pair_requires_matching_value() -> None:
    s = site(e_string='"status":"active"', m_code=200, m_string='"status":"deleted"')
    r = detect(s, "alice", outcome(resp(200, '{"status": "suspended"}', JSON)))
    assert r.verdict is Verdict.UNKNOWN
    assert not kinds(r) & {K.E_STRING_JSON, K.M_STRING_JSON}


def test_json_value_types_are_compared_strictly() -> None:
    s = site(e_string='"exists":true', e_code=200, m_code=200, m_string='"exists":false')
    assert detect(s, "alice", outcome(resp(200, '{"exists": true}', JSON))).verdict is Verdict.FOUND
    assert (
        detect(s, "alice", outcome(resp(200, '{"exists": false}', JSON))).verdict
        is Verdict.NOT_FOUND
    )
    assert detect(s, "alice", outcome(resp(200, '{"exists": 1}', JSON))).verdict is Verdict.UNKNOWN


def test_json_negative_structural() -> None:
    s = site(m_string='"message":"Not Found"')
    r = detect(s, "alice", outcome(resp(404, '{"message": "Not Found"}', JSON)))
    assert r.verdict is Verdict.NOT_FOUND
    assert {K.STATUS_MISSING, K.M_STRING_JSON} <= kinds(r)


def test_nested_json_is_searched() -> None:
    r = detect(
        site(), "alice", outcome(resp(200, '{"data": [{"user": {"login": "alice"}}]}', JSON))
    )
    assert r.verdict is Verdict.FOUND


# --- HTML ----------------------------------------------------------------------------------------


PROFILE = """<html><head><title>alice - Profile</title>
<link rel="canonical" href="https://site.test/u/alice"></head>
<body><div id="main" class="profile-card large" data-user="alice">
<h1>alice</h1></div></body></html>"""


def test_html_positive_structural_tag() -> None:
    s = site(e_string='<div class="profile-card">', m_string="")
    r = detect(s, "alice", outcome(resp(200, PROFILE, HTML)))
    assert r.verdict is Verdict.FOUND
    assert {K.E_STRING_HTML, K.PROFILE_METADATA} <= kinds(r)


def test_html_attribute_signature_ignores_order_and_quotes() -> None:
    s = site(e_string="data-user='alice'", m_string="")
    r = detect(s, "alice", outcome(resp(200, PROFILE, HTML)))
    assert K.E_STRING_HTML in kinds(r)


def test_html_text_signature_falls_back_to_substring() -> None:
    s = site(e_string="<title>alice - Profile</title>", m_string="")
    r = detect(s, "alice", outcome(resp(200, PROFILE, HTML)))
    assert r.verdict is Verdict.FOUND
    assert K.E_STRING_TEXT in kinds(r)


def test_html_negative_signature() -> None:
    s = site(m_string='<div class="empty-state">')
    body = '<html><title>Oops</title><div class="empty-state big">No user</div></html>'
    r = detect(s, "alice", outcome(resp(404, body, HTML)))
    assert r.verdict is Verdict.NOT_FOUND
    assert K.M_STRING_HTML in kinds(r)


# --- ambiguity: never status alone ---------------------------------------------------


def test_status_match_without_signature_is_unknown() -> None:
    r = detect(site(), "alice", outcome(resp(200, "<html>something else</html>", HTML)))
    assert r.verdict is Verdict.UNKNOWN


def test_generic_200_with_shared_codes_and_no_signature_is_unknown() -> None:
    s = site(e_code=200, m_code=200, e_string='"login":', m_string='"error":')
    r = detect(s, "alice", outcome(resp(200, "<html>Welcome!</html>", HTML)))
    assert r.verdict is Verdict.UNKNOWN
    assert K.STATUS_SHARED in kinds(r)


def test_shared_codes_with_empty_m_string_never_infer_not_found_from_status() -> None:
    s = site(e_code=200, m_code=200, e_string='"login":', m_string="")
    r = detect(s, "alice", outcome(resp(200, '{"other": 1}', JSON)))
    assert r.verdict is Verdict.UNKNOWN


def test_discriminating_status_with_empty_m_string_is_not_found() -> None:
    r = detect(site(m_string=""), "alice", outcome(resp(404, "whatever")))
    assert r.verdict is Verdict.NOT_FOUND


def test_both_signatures_present_is_unknown() -> None:
    s = site(e_code=200, m_code=200, e_string='"login":', m_string='"deleted":true')
    r = detect(s, "alice", outcome(resp(200, '{"login": "alice", "deleted": true}', JSON)))
    assert r.verdict is Verdict.UNKNOWN
    assert "conflicting" in r.reason


def test_unexpected_status_is_unknown() -> None:
    assert detect(site(), "alice", outcome(resp(410, "gone"))).verdict is Verdict.UNKNOWN


def test_plain_403_is_unknown_not_blocked() -> None:
    assert detect(site(), "alice", outcome(resp(403, "forbidden"))).verdict is Verdict.UNKNOWN


# --- soft 404, redirects, generic responses ------------------------------------------------------


def test_soft_404_page_is_not_found() -> None:
    s = site(e_string='<div class="profile-card">', m_string="")
    body = "<html><title>Page Not Found | Site</title><h1>Sorry</h1></html>"
    r = detect(s, "alice", outcome(resp(200, body, HTML)))
    assert r.verdict is Verdict.NOT_FOUND
    assert K.SOFT_404 in kinds(r)


def test_soft_404_conflicting_with_signature_is_unknown() -> None:
    s = site(e_string="alice", m_string="")
    body = "<html><title>User not found</title><p>alice</p></html>"
    r = detect(s, "alice", outcome(resp(200, body, HTML)))
    assert r.verdict is Verdict.UNKNOWN


def test_soft_404_ignores_phrases_from_the_username_itself() -> None:
    s = site(e_string="<h1>", m_string="")
    body = "<html><title>user404 profile</title><h1>user404</h1></html>"
    r = detect(s, "user404", outcome(resp(200, body, HTML)))
    assert K.SOFT_404 not in kinds(r)


def test_redirect_to_homepage_is_not_found() -> None:
    s = site(e_string='<div class="profile-card">', m_string="")
    chain = (
        resp(302, "", {"Location": "/"}),
        resp(200, "<html><title>Home</title></html>", HTML, url="https://site.test/"),
    )
    r = detect(s, "alice", outcome(*chain))
    assert r.verdict is Verdict.NOT_FOUND
    assert K.REDIRECT_AWAY in kinds(r)


def test_redirect_to_canonical_profile_is_followed_evidence() -> None:
    chain = (
        resp(301, "", {"Location": "/users/Alice"}),
        resp(200, '{"login": "Alice"}', JSON, url="https://site.test/users/Alice"),
    )
    r = detect(site(), "alice", outcome(*chain))
    assert r.verdict is Verdict.FOUND
    assert K.REDIRECT_AWAY not in kinds(r)


def test_redirect_signal_status_is_not_found() -> None:
    s = site(m_code=302, m_string="")
    r = detect(s, "alice", outcome(resp(302, "", {"Location": "/"})))
    assert r.verdict is Verdict.NOT_FOUND


def test_rejected_offsite_redirect_is_unknown() -> None:
    r = detect(
        site(),
        "alice",
        outcome(
            resp(302, "", {"Location": "https://alice.example/"}),
            redirect_rejected="x: not allowlisted",
        ),
    )
    assert r.verdict is Verdict.UNKNOWN
    assert "redirect not followed" in r.reason


def test_generic_response_identical_to_random_username_is_unknown() -> None:
    s = site(e_string="<body>", m_string="")
    page = "<html><title>Welcome {u}</title><body>Search results for {u}: nothing yet</body></html>"
    target = outcome(resp(200, page.format(u="alice"), HTML))
    control = outcome(resp(200, page.format(u="zq7f3k2m9x0a"), HTML))
    r = detect(s, "alice", target, control, "zq7f3k2m9x0a")
    assert r.verdict is Verdict.UNKNOWN
    assert K.GENERIC_RESPONSE in kinds(r)


def test_distinct_control_response_keeps_found() -> None:
    s = site(e_string="<body>", m_string="")
    target = outcome(
        resp(200, f"<html><body>{'profile bio posts followers ' * 20}</body></html>", HTML)
    )
    control = outcome(resp(200, "<html><body>nothing here</body></html>", HTML))
    r = detect(s, "alice", target, control, "zq7f3k2m9x0a")
    assert r.verdict is Verdict.FOUND
    assert K.GENERIC_RESPONSE not in kinds(r)


# --- blocking and errors ---------------------------------------------------------------


def test_captcha_page_is_blocked() -> None:
    body = "<html><title>Security check</title><div class='g-recaptcha'></div></html>"
    r = detect(site(), "alice", outcome(resp(403, body, HTML)))
    assert r.verdict is Verdict.BLOCKED
    assert r.block is not None


def test_cloudflare_challenge_is_blocked() -> None:
    r = detect(site(), "alice", outcome(resp(403, "", {"cf-mitigated": "challenge"})))
    assert r.verdict is Verdict.BLOCKED


def test_login_redirect_is_blocked() -> None:
    r = detect(site(), "alice", outcome(resp(302, "", {"Location": "/login?next=/u/alice"})))
    assert r.verdict is Verdict.BLOCKED


def test_rate_limited_is_blocked() -> None:
    assert detect(site(), "alice", outcome(resp(429, "slow down"))).verdict is Verdict.BLOCKED


def test_suggestive_captcha_on_profile_keeps_found_with_signal() -> None:
    body = '{"login": "alice", "widget": "g-recaptcha"}'
    r = detect(site(), "alice", outcome(resp(200, body, JSON)))
    assert r.verdict is Verdict.FOUND
    assert K.SUGGESTIVE_BLOCK in kinds(r)


@pytest.mark.parametrize("kind", list(ErrorKind))
def test_transport_errors_are_error_verdicts(kind: ErrorKind) -> None:
    r = detect(site(), "alice", outcome(error=TransportError(kind, "boom")))
    assert r.verdict is Verdict.ERROR
    assert r.reason.startswith(str(kind))
