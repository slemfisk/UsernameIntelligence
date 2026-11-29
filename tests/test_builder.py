import json

import pytest

from username_intel.engine.builder import (
    NotApplicableError,
    UsernameError,
    build_request,
    fill_template,
    normalize_username,
)
from username_intel.engine.url_policy import HostAllowlist, PolicyViolationError, UrlPolicy

from factories import site_model

POLICY = UrlPolicy(
    HostAllowlist(
        frozenset({"api.github.com", "github.com", "api.example.com", "plain.example"}),
        frozenset({"blogspot.com"}),
    )
)

# --- username normalization ------------------------------------------------------------


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("torvalds", "torvalds"),
        ("  torvalds\t", "torvalds"),  # trimmed
        ("Café", "Café"),  # NFC
        ("john.doe-99_x", "john.doe-99_x"),
        ("øystein", "øystein"),
        ("a" * 100, "a" * 100),
    ],
)
def test_valid_usernames(raw: str, expected: str) -> None:
    assert normalize_username(raw) == expected


@pytest.mark.parametrize(
    ("raw", "match"),
    [
        ("", "empty"),
        ("   ", "empty"),
        ("a" * 101, "longer than 100"),
        ("john doe", "whitespace"),
        ("john\x00doe", "control"),
        ("john\r\nHost: evil", "control"),  # header/line injection
        ("john​doe", "control"),  # zero-width space (category Cf)
        ("john‮doe", "control"),  # right-to-left override
        (".", "only of dots"),
        ("..", "only of dots"),
    ],
)
def test_invalid_usernames(raw: str, match: str) -> None:
    with pytest.raises(UsernameError, match=match):
        normalize_username(raw)


# --- URL building --------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("username", "expected_path"),
    [
        ("torvalds", "/users/torvalds"),
        ("a/../b", "/users/a%2F..%2Fb"),  # no path traversal
        ("a?x=1#f", "/users/a%3Fx%3D1%23f"),  # no query/fragment injection
        ("50%", "/users/50%25"),
        ("øystein", "/users/%C3%B8ystein"),  # UTF-8 percent-encoding
        ("{account}", "/users/%7Baccount%7D"),  # no recursive placeholder expansion
        ("a+b&c", "/users/a%2Bb%26c"),
    ],
)
def test_url_encoding(username: str, expected_path: str) -> None:
    req = build_request(site_model(), username, POLICY)
    assert req.url == f"https://api.github.com{expected_path}"
    assert req.method == "GET"
    assert req.body is None


def test_query_placeholder_is_encoded() -> None:
    s = site_model(uri_check="https://api.example.com/check?u={account}&x=1", uri_pretty=None)
    assert build_request(s, "a&admin=1", POLICY).url.endswith("?u=a%26admin%3D1&x=1")


def test_format_braces_in_template_are_left_alone() -> None:
    s = site_model(uri_check="https://api.example.com/{0}/{account}/{x}", uri_pretty=None)
    assert build_request(s, "bob", POLICY).url == "https://api.example.com/%7B0%7D/bob/%7Bx%7D"


def test_request_metadata() -> None:
    req = build_request(
        site_model(rate={"per_host_concurrency": 1, "min_gap_ms": 1500}), "x", POLICY
    )
    assert req.host == "api.github.com"
    assert req.allowed_hosts == frozenset({"api.github.com", "github.com"})
    assert req.limits is not None
    assert (req.limits.concurrency, req.limits.min_interval) == (1, 1.5)
    assert req.stop_statuses == frozenset()


def test_3xx_signal_statuses_are_stop_statuses() -> None:
    req = build_request(site_model(m_code=302), "x", POLICY)
    assert req.stop_statuses == frozenset({302})


# --- host templates ----------------------------------------------------------------------


def test_account_in_host_becomes_lowercase_dns_label() -> None:
    s = site_model(uri_check="https://{account}.blogspot.com/?hl=en", uri_pretty=None)
    req = build_request(s, "Alice-Blog", POLICY)
    assert req.url == "https://alice-blog.blogspot.com/?hl=en"
    assert req.allowed_hosts == frozenset({"alice-blog.blogspot.com"})


@pytest.mark.parametrize("username", ["a.b", "a_b", "-ab", "øystein", "x" * 64])
def test_account_in_host_rejects_non_labels(username: str) -> None:
    s = site_model(uri_check="https://{account}.blogspot.com/", uri_pretty=None)
    with pytest.raises(NotApplicableError, match="DNS label"):
        build_request(s, username, POLICY)


def test_fill_template_host_label_and_path_encoded_separately() -> None:
    url = fill_template("https://{account}.blogspot.com/u/{account}", "Bob")
    assert url == "https://bob.blogspot.com/u/Bob"


# --- site constraints ----------------------------------------------------------------------


def test_strip_bad_char_applied_before_encoding() -> None:
    req = build_request(site_model(strip_bad_char=".-"), "jo.hn-doe", POLICY)
    assert req.url.endswith("/users/johndoe")


def test_strip_to_empty_is_not_applicable() -> None:
    with pytest.raises(NotApplicableError, match="empty"):
        build_request(site_model(strip_bad_char="ab"), "abab", POLICY)


def test_charset_and_length_constraints() -> None:
    s = site_model(charset="^[a-z0-9-]+$", min_len=3, max_len=10)
    assert build_request(s, "ok-name", POLICY)
    for name, match in [("Bad_Name", "charset"), ("ab", "length"), ("abcdefghijk", "length")]:
        with pytest.raises(NotApplicableError, match=match):
            build_request(s, name, POLICY)


def test_disabled_site_is_not_applicable() -> None:
    with pytest.raises(NotApplicableError, match="disabled"):
        build_request(site_model(valid=False), "x", POLICY)


def test_invalid_username_propagates() -> None:
    with pytest.raises(UsernameError):
        build_request(site_model(), "bad name", POLICY)


# --- POST ------------------------------------------------------------------------------------


def test_json_post_body_is_escaped() -> None:
    s = site_model(
        uri_check="https://api.example.com/check",
        uri_pretty=None,
        post_body='{"username":"{account}","x":{"y":1}}',
        headers={"Content-Type": "application/json"},
    )
    req = build_request(s, 'a"b\\c', POLICY)
    assert req.method == "POST"
    assert req.body is not None
    assert json.loads(req.body) == {"username": 'a"b\\c', "x": {"y": 1}}  # no JSON injection
    assert req.url == "https://api.example.com/check"


def test_form_post_body_is_percent_encoded() -> None:
    s = site_model(
        uri_check="https://api.example.com/check",
        uri_pretty=None,
        post_body="user={account}&check=1",
        headers={"Content-Type": "application/x-www-form-urlencoded; charset=UTF-8"},
    )
    assert build_request(s, "a&admin=1", POLICY).body == b"user=a%26admin%3D1&check=1"


def test_unknown_body_type_only_accepts_plain_names() -> None:
    s = site_model(
        uri_check="https://api.example.com/check",
        uri_pretty=None,
        post_body="<user>{account}</user>",
        headers={"Content-Type": "text/xml"},
    )
    assert build_request(s, "plain.name", POLICY).body == b"<user>plain.name</user>"
    with pytest.raises(NotApplicableError, match="safely encode"):
        build_request(s, "a<b>", POLICY)


# --- policy enforcement ----------------------------------------------------------------------


def test_http_site_is_rejected() -> None:
    s = site_model(uri_check="http://plain.example/{account}", uri_pretty=None)
    with pytest.raises(PolicyViolationError, match="not https"):
        build_request(s, "x", POLICY)


def test_non_allowlisted_site_is_rejected() -> None:
    s = site_model(uri_check="https://unlisted.example/{account}", uri_pretty=None)
    with pytest.raises(PolicyViolationError, match="not allowlisted"):
        build_request(s, "x", POLICY)


@pytest.mark.parametrize("header", ["Host", "content-length", "Transfer-Encoding", "Connection"])
def test_forbidden_site_headers(header: str) -> None:
    with pytest.raises(PolicyViolationError, match="forbidden headers"):
        build_request(site_model(headers={header: "x"}), "x", POLICY)
