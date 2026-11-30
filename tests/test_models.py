"""One test (or parametrized case) per validation rule in models.py."""

import json
from datetime import date
from typing import Any

import pytest
from pydantic import ValidationError

from username_intel.models import Category, Dataset, Protection, Site

from factories import dataset, site


def parse_site(data: dict[str, Any]) -> Site:
    return Site.model_validate_json(json.dumps(data))


def parse_dataset(data: dict[str, Any]) -> Dataset:
    return Dataset.model_validate_json(json.dumps(data))


def assert_rejected(data: dict[str, Any], match: str) -> None:
    with pytest.raises(ValidationError, match=match):
        parse_site(data)


# --- baseline -------------------------------------------------------------------


def test_valid_site_and_defaults() -> None:
    s = parse_site(site())
    assert s.valid is True
    assert s.protection == []
    assert s.cat is Category.CODING
    assert s.lint() == []


def test_all_extension_fields_accepted() -> None:
    s = parse_site(
        site(
            headers={"Accept": "application/json"},
            strip_bad_char=".",
            valid=False,
            protection=["cloudflare", "user-agent"],
            min_len=1,
            max_len=39,
            charset="^[A-Za-z0-9-]+$",
            rate={"per_host_concurrency": 2, "min_gap_ms": 500},
            last_verified="2026-11-28",
            verified_by="ci",
            status="degraded",
        )
    )
    assert s.last_verified == date(2026, 11, 28)
    assert s.protection == [Protection.CLOUDFLARE, Protection.USER_AGENT]
    assert s.rate is not None
    assert s.rate.min_gap_ms == 500


def test_models_are_immutable() -> None:
    s = parse_site(site())
    with pytest.raises(ValidationError):
        s.name = "other"  # type: ignore[misc]


# --- structure and types ----------------------------------------------------------


@pytest.mark.parametrize(
    "field", ["name", "uri_check", "e_code", "e_string", "m_code", "m_string", "known", "cat"]
)
def test_required_fields(field: str) -> None:
    data = site()
    del data[field]
    assert_rejected(data, "Field required")


def test_unknown_field_forbidden() -> None:
    assert_rejected(site(e_cod=200), "Extra inputs are not permitted")


@pytest.mark.parametrize("value", ["200", 200.0, True])
def test_status_code_strict_int(value: object) -> None:
    assert_rejected(site(e_code=value), "e_code")


@pytest.mark.parametrize("value", [99, 600])
def test_status_code_range(value: int) -> None:
    assert_rejected(site(m_code=value), "m_code")


def test_empty_name_rejected() -> None:
    assert_rejected(site(name=""), "name")


@pytest.mark.parametrize(
    "url",
    ["ftp://example.com/{account}", "example.com/{account}", "https://exa mple.com/{account}", ""],
)
def test_uri_check_must_be_http_url(url: str) -> None:
    assert_rejected(site(uri_check=url), "uri_check")


def test_uri_pretty_must_be_http_url() -> None:
    assert_rejected(site(uri_pretty="javascript:alert(1)"), "uri_pretty")


def test_headers_must_not_be_empty() -> None:
    assert_rejected(site(headers={}), "headers")


def test_header_name_must_not_be_empty() -> None:
    assert_rejected(site(headers={"": "x"}), "headers")


def test_header_value_must_be_string() -> None:
    assert_rejected(site(headers={"X-Retries": 3}), "headers")


def test_strip_bad_char_must_not_be_empty() -> None:
    assert_rejected(site(strip_bad_char=""), "strip_bad_char")


def test_known_must_not_be_empty() -> None:
    assert_rejected(site(known=[]), "known")


def test_known_items_must_not_be_empty() -> None:
    assert_rejected(site(known=["torvalds", ""]), "known")


def test_known_must_be_unique() -> None:
    assert_rejected(site(known=["torvalds", "torvalds"]), "duplicate items")


def test_invalid_category() -> None:
    assert_rejected(site(cat="Social"), "cat")


def test_invalid_protection() -> None:
    assert_rejected(site(protection=["recaptcha"]), "protection")


def test_protection_must_be_unique() -> None:
    assert_rejected(site(protection=["cloudflare", "cloudflare"]), "duplicate items")


def test_valid_must_be_bool() -> None:
    assert_rejected(site(valid="false"), "valid")


def test_invalid_status() -> None:
    assert_rejected(site(status="dead"), "status")


@pytest.mark.parametrize("value", ["2026-13-01", "28.11.2026", 20261128])
def test_invalid_last_verified(value: object) -> None:
    assert_rejected(site(last_verified=value), "last_verified")


def test_empty_verified_by_rejected() -> None:
    assert_rejected(site(verified_by=""), "verified_by")


@pytest.mark.parametrize(
    "rate",
    [{"per_host_concurrency": 0}, {"min_gap_ms": -1}, {"min_gap_ms": 1.5}, {"burst": 3}],
)
def test_invalid_rate(rate: dict[str, Any]) -> None:
    assert_rejected(site(rate=rate), "rate")


@pytest.mark.parametrize("field", ["min_len", "max_len"])
def test_lengths_must_be_positive(field: str) -> None:
    assert_rejected(site(**{field: 0}), field)


# --- cross-field rules ----------------------------------------------------------


def test_get_requires_account_placeholder_in_uri_check() -> None:
    assert_rejected(site(uri_check="https://api.github.com/users/"), "uri_check must contain")


def test_post_body_with_placeholder_and_headers_is_valid() -> None:
    s = parse_site(
        site(
            uri_check="https://example.com/api/check",
            post_body='{"username":"{account}"}',
            headers={"Content-Type": "application/json"},
        )
    )
    assert s.post_body is not None


def test_post_body_requires_placeholder() -> None:
    data = site(post_body='{"username":"x"}', headers={"Content-Type": "application/json"})
    assert_rejected(data, "post_body must contain")


def test_post_body_requires_headers() -> None:
    assert_rejected(site(post_body='{"username":"{account}"}'), "post_body requires headers")


def test_same_codes_require_e_string() -> None:
    assert_rejected(site(m_code=200, e_string=""), "e_string must be non-empty")


def test_same_codes_require_distinct_strings() -> None:
    assert_rejected(site(m_code=200, m_string='"login":'), "must differ")


def test_same_codes_with_distinct_strings_is_valid() -> None:
    assert parse_site(site(m_code=200)).m_code == 200


def test_min_len_not_above_max_len() -> None:
    assert_rejected(site(min_len=5, max_len=3), r"min_len \(5\) > max_len \(3\)")


def test_charset_must_compile() -> None:
    assert_rejected(site(charset="[a-z"), "charset regex is not allowed")


def test_known_must_match_charset() -> None:
    assert_rejected(site(charset="^[a-z]+$", known=["torvalds", "Octo-Cat"]), "does not match")


def test_charset_is_full_match_even_without_anchors() -> None:
    assert_rejected(site(charset="[a-z]+", known=["torvalds", "octo cat"]), "does not match")


def test_known_must_respect_length_limits() -> None:
    assert_rejected(site(max_len=6), "violates min_len/max_len")
    assert_rejected(site(min_len=9), "violates min_len/max_len")


def test_all_cross_field_problems_reported_together() -> None:
    with pytest.raises(ValidationError) as exc:
        parse_site(site(uri_check="https://x.test/", min_len=5, max_len=3))
    assert "uri_check must contain" in str(exc.value)
    assert "min_len (5) > max_len (3)" in str(exc.value)


# --- lint warnings (non-fatal) ----------------------------------------------------


def test_lint_single_known_account() -> None:
    assert parse_site(site(known=["torvalds"])).lint() == ["fewer than 2 known accounts"]


def test_lint_empty_e_string() -> None:
    assert parse_site(site(e_string="")).lint() == [
        "empty e_string: existence decided by status code alone"
    ]


def test_lint_same_codes_empty_m_string() -> None:
    assert parse_site(site(m_code=200, m_string="")).lint() == [
        "e_code == m_code with empty m_string: weak not-found detection"
    ]


# --- dataset-level rules ------------------------------------------------------------


def test_valid_dataset() -> None:
    assert len(parse_dataset(dataset()).sites) == 1


def test_categories_must_list_every_category() -> None:
    cats = [c.value for c in Category if c is not Category.SEARCH]
    with pytest.raises(ValidationError, match=r"categories is missing: \['search'\]"):
        parse_dataset(dataset(categories=cats))


def test_categories_must_be_unique() -> None:
    cats = [c.value for c in Category] + ["social"]
    with pytest.raises(ValidationError, match="duplicate items"):
        parse_dataset(dataset(categories=cats))


def test_categories_must_be_known() -> None:
    cats = [c.value for c in Category] + ["forums"]
    with pytest.raises(ValidationError, match="categories"):
        parse_dataset(dataset(categories=cats))


def test_site_names_unique_case_insensitive() -> None:
    with pytest.raises(ValidationError, match=r"duplicate site names.*\['github'\]"):
        parse_dataset(dataset(site(), site(name="github")))


@pytest.mark.parametrize(
    ("field", "value"),
    [("license", []), ("license", [""]), ("authors", []), ("authors", ["a", "a"])],
)
def test_license_and_authors(field: str, value: list[str]) -> None:
    with pytest.raises(ValidationError, match=field):
        parse_dataset(dataset(**{field: value}))


def test_dataset_unknown_field_forbidden() -> None:
    with pytest.raises(ValidationError, match="Extra inputs are not permitted"):
        parse_dataset(dataset(version="1"))


def test_empty_site_list_allowed() -> None:
    data = dataset()
    data["sites"] = []
    assert parse_dataset(data).sites == []


# --- explicit, stable site IDs ------------------------------------------------------------


def test_explicit_site_id_is_used() -> None:
    from username_intel.models import effective_site_ids

    data = dataset(
        site(id="gh", name="GitHub"), site(name="Other", uri_check="https://o.test/{account}")
    )
    assert effective_site_ids(parse_dataset(data).sites) == ["gh", "other"]


@pytest.mark.parametrize("bad", ["GitHub", "-gh", "gh-", "g h", "a" * 129, ""])
def test_explicit_site_id_format(bad: str) -> None:
    with pytest.raises(ValidationError, match="id"):
        parse_site(site(id=bad))


def test_duplicate_explicit_ids_are_rejected() -> None:
    data = dataset(
        site(id="dup"), site(id="dup", name="Other", uri_check="https://o.test/{account}")
    )
    with pytest.raises(ValidationError, match=r"duplicate site ids: \['dup'\]"):
        parse_dataset(data)


def test_explicit_id_colliding_with_a_derived_id_is_rejected() -> None:
    # "Other" derives the id "other"; claiming it explicitly elsewhere would merge two histories
    data = dataset(
        site(id="other", name="GitHub"), site(name="Other", uri_check="https://o.test/{account}")
    )
    with pytest.raises(ValidationError, match=r"duplicate site ids: \['other'\]"):
        parse_dataset(data)


def test_derived_ids_are_unchanged_from_phase_3() -> None:
    from username_intel.models import derived_site_id
    from username_intel.scan.registry import site_id

    assert site_id is derived_site_id
    assert derived_site_id("Yahoo! JAPAN Auction") == "yahoo-japan-auction"


def test_missing_test_accounts_must_not_overlap_known_accounts() -> None:
    import json

    from username_intel.models import Site

    def load(missing: list[str]) -> Site:
        base = {
            "name": "X",
            "uri_check": "https://x.test/{account}",
            "e_code": 200,
            "e_string": "profile",
            "m_code": 404,
            "m_string": "",
            "known": ["alice", "bob"],
            "cat": "social",
        }
        return Site.model_validate_json(json.dumps(base | {"missing_test": missing}))

    assert load(["zz1", "zz2"]).missing_test == ["zz1", "zz2"]
    with pytest.raises(ValueError, match="both known and missing_test"):
        load(["alice"])
    with pytest.raises(ValueError, match="duplicate items"):
        load(["zz1", "zz1"])
