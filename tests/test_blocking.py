import httpx
import pytest

from username_intel.engine.blocking import BlockKind, detect_block
from username_intel.engine.common import HttpResponse


def resp(
    status: int = 200,
    body: str = "",
    url: str = "https://site.test/u/alice",
    **headers: str,
) -> HttpResponse:
    hdrs = httpx.Headers({k.replace("_", "-"): v for k, v in headers.items()})
    return HttpResponse(url, status, hdrs, body.encode())


def test_normal_page_is_not_blocked() -> None:
    assert detect_block(resp(200, "<title>alice - Profile</title><h1>alice</h1>")) is None
    assert detect_block(resp(404, "<title>Not found</title>")) is None


@pytest.mark.parametrize(
    ("response", "kind"),
    [
        (resp(403, "<html></html>", cf_mitigated="challenge"), BlockKind.CHALLENGE),
        (resp(403, "<title>Just a moment...</title>"), BlockKind.CHALLENGE),
        (resp(503, "<title>Attention Required! | Cloudflare</title>"), BlockKind.CHALLENGE),
        (resp(200, "<title>Making sure you're not a bot!</title>"), BlockKind.CHALLENGE),
        (resp(403, "<title>DDoS-Guard</title>"), BlockKind.CHALLENGE),
        (resp(403, "<script src='/cdn-cgi/challenge-platform/h/b'></script>"), BlockKind.CHALLENGE),
        (resp(405, "<div>awswaf</div>"), BlockKind.CHALLENGE),
        (resp(202, "", x_amzn_waf_action="captcha"), BlockKind.WAF),
        (resp(403, "<div class='g-recaptcha'></div>"), BlockKind.CAPTCHA),
        (resp(403, "<div class='h-captcha'></div>"), BlockKind.CAPTCHA),
        (resp(403, "{}", x_datadome="protected"), BlockKind.CAPTCHA),
        (resp(429, "slow down"), BlockKind.RATE_LIMITED),
        (resp(401, ""), BlockKind.AUTH_REQUIRED),
    ],
)
def test_definitive_blocks(response: HttpResponse, kind: BlockKind) -> None:
    block = detect_block(response)
    assert block is not None
    assert block.kind is kind
    assert block.definitive


@pytest.mark.parametrize(
    "location",
    [
        "https://site.test/login?next=/u/alice",
        "/accounts/login/",
        "https://accounts.google.com/ServiceLogin?continue=x",
        "/users/sign_in",
        "/signin",
        "/session/new",
    ],
)
def test_login_redirect_is_blocked(location: str) -> None:
    block = detect_block(resp(302, location=location))
    assert block is not None
    assert block.kind is BlockKind.LOGIN_REQUIRED


def test_followed_redirect_to_login_page_is_blocked() -> None:
    final = resp(200, "<form>", url="https://site.test/login?next=%2Fu%2Falice")
    block = detect_block(final, redirected=True)
    assert block is not None
    assert block.kind is BlockKind.LOGIN_REQUIRED
    assert detect_block(final, redirected=False) is None  # the check URL itself isn't login


def test_profile_paths_that_contain_login_words_are_not_blocked() -> None:
    assert detect_block(resp(302, location="/u/loginhelper")) is None
    assert detect_block(resp(302, location="/blog/authors/alice")) is None


def test_captcha_widget_on_normal_page_is_only_suggestive() -> None:
    block = detect_block(resp(200, "<h1>alice</h1><script src='recaptcha/api.js'></script>"))
    assert block is not None
    assert block.kind is BlockKind.CAPTCHA
    assert not block.definitive


def test_waf_edge_403_without_markers_is_suggestive() -> None:
    block = detect_block(resp(403, "forbidden", server="cloudflare"))
    assert block is not None
    assert block.kind is BlockKind.WAF
    assert not block.definitive


def test_plain_403_is_unknown_not_blocked() -> None:
    assert detect_block(resp(403, "forbidden", server="nginx")) is None


def test_site_status_is_not_a_block_by_itself() -> None:
    assert detect_block(resp(401, ""), site_statuses=frozenset({401})) is None
    assert detect_block(resp(429, ""), site_statuses=frozenset({429})) is None
    # but explicit challenge markers still win
    challenge = detect_block(
        resp(401, "", cf_mitigated="challenge"), site_statuses=frozenset({401})
    )
    assert challenge is not None
    assert challenge.definitive


def test_markers_in_body_are_case_insensitive() -> None:
    assert detect_block(resp(403, "<TITLE>JUST A MOMENT...</TITLE>")) is not None
