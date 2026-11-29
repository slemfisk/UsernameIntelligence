from pathlib import Path

import pytest

from username_intel.dataset import ChecksumMismatchError, checksum, load_dataset
from username_intel.models import Category
from username_intel.scan.registry import SiteRegistry, site_id

from factories import dataset, site, write

ROOT = Path(__file__).resolve().parents[1]


def sites() -> list[dict[str, object]]:
    return [
        site(name="GitHub", cat="coding"),
        site(name="GitLab", cat="coding", uri_check="https://gitlab.test/{account}"),
        site(name="Mastodon Social", cat="social", uri_check="https://social.test/@{account}"),
        site(name="Adult Site", cat="xx NSFW xx", uri_check="https://nsfw.test/{account}"),
        site(name="Retired", cat="social", uri_check="https://old.test/{account}", valid=False),
        site(name="Plain HTTP", cat="misc", uri_check="http://plain.test/{account}"),
    ]


@pytest.fixture
def registry(tmp_path: Path) -> SiteRegistry:
    return SiteRegistry.from_path(write(tmp_path / "d.json", dataset(*sites())))


def test_enabled_sites_indexed_by_id(registry: SiteRegistry) -> None:
    assert [s.id for s in registry.sites] == ["github", "gitlab", "mastodon-social", "adult-site"]
    assert registry.get("gitlab").name == "GitLab"
    with pytest.raises(KeyError):
        registry.get("retired")  # excluded sites are not retrievable


def test_disabled_and_policy_invalid_sites_are_excluded(registry: SiteRegistry) -> None:
    excluded = {e.id: e.reason for e in registry.excluded}
    assert excluded["retired"] == "disabled (valid: false)"
    assert "not https" in excluded["plain-http"]
    assert set(excluded) == {"retired", "plain-http"}


def test_category_index_and_counts(registry: SiteRegistry) -> None:
    assert [s.id for s in registry.by_category(Category.CODING)] == ["github", "gitlab"]
    assert registry.by_category(Category.MUSIC) == ()
    assert registry.category_counts() == {
        Category.CODING: 2,
        Category.SOCIAL: 1,
        Category.NSFW: 1,
    }


def test_select_default_excludes_nsfw(registry: SiteRegistry) -> None:
    assert "adult-site" not in [s.id for s in registry.select()]
    assert "adult-site" in [s.id for s in registry.select(include_nsfw=True)]


def test_select_by_category(registry: SiteRegistry) -> None:
    assert [s.id for s in registry.select([Category.SOCIAL])] == ["mastodon-social"]
    assert [s.id for s in registry.select([Category.NSFW])] == ["adult-site"]  # explicit opt-in
    assert registry.select([Category.MUSIC]) == ()


def test_checksum_and_version_are_preserved(tmp_path: Path) -> None:
    data = dataset(*sites())
    path = write(tmp_path / "d.json", data)
    registry = SiteRegistry.from_path(path)
    assert registry.sha256 == checksum(data) == load_dataset(path).sha256
    assert registry.version == registry.sha256[:12]


def test_pinned_checksum_is_enforced(tmp_path: Path) -> None:
    path = write(tmp_path / "d.json", dataset(*sites()))
    with pytest.raises(ChecksumMismatchError):
        SiteRegistry.from_path(path, expected_sha256="0" * 64)


def test_default_policy_allows_only_dataset_hosts(registry: SiteRegistry) -> None:
    assert registry.policy.allowlist.permits("gitlab.test")
    assert not registry.policy.allowlist.permits("plain.test")  # http site never allowlisted
    assert not registry.policy.allowlist.permits("evil.test")


@pytest.mark.parametrize(
    ("name", "expected"),
    [("GitHub", "github"), ("Yahoo! JAPAN Auction", "yahoo-japan-auction"), ("Café", "cafe")],
)
def test_site_id_slugs(name: str, expected: str) -> None:
    assert site_id(name) == expected


def test_site_id_for_non_ascii_name_is_a_stable_hash() -> None:
    name = "Военное"
    assert site_id(name).startswith("site-")
    assert site_id(name) == site_id(name)


def test_site_id_keeps_a_hash_when_letters_are_lost() -> None:
    sid = site_id("Чатовка.net")
    assert sid.startswith("net-")
    assert len(sid) == len("net-") + 8
    assert site_id("Café") == "cafe"  # accents decompose; nothing lost


def test_colliding_slugs_are_disambiguated(tmp_path: Path) -> None:
    data = dataset(site(name="Foo Bar"), site(name="foo-bar", uri_check="https://x.test/{account}"))
    registry = SiteRegistry.from_path(write(tmp_path / "d.json", data))
    ids = [s.id for s in registry.sites]
    assert len(set(ids)) == 2
    assert all(i.startswith("foo-bar-") for i in ids)


def test_seed_dataset_registry() -> None:
    registry = SiteRegistry.from_path(ROOT / "data" / "sites.json")
    assert [s.id for s in registry.sites] == ["github"]
    assert registry.excluded == ()
