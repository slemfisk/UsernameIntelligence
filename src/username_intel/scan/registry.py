"""Index the validated dataset's checkable sites by stable ID and by category.

Validation is not repeated here: input is a ``LoadedDataset`` (already schema + model checked).
Site IDs are ``models.effective_site_ids``: the dataset's explicit ``id``, else a name slug.
A site is excluded when it is disabled, or when the engine's own builder refuses it under the
URL policy (e.g. plain http) for its known accounts.
"""

from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path

from username_intel.dataset import LoadedDataset, load_dataset
from username_intel.engine.builder import NotApplicableError, UsernameError, build_request
from username_intel.engine.url_policy import HostAllowlist, PolicyViolationError, UrlPolicy
from username_intel.models import Category, Site, derived_site_id, effective_site_ids


@dataclass(frozen=True)
class RegisteredSite:
    id: str
    site: Site

    @property
    def name(self) -> str:
        return self.site.name

    @property
    def category(self) -> Category:
        return self.site.cat


@dataclass(frozen=True)
class ExcludedSite:
    id: str
    name: str
    category: Category
    reason: str


site_id = derived_site_id  # Phase 3 name, kept for compatibility


def _exclusion_reason(site: Site, policy: UrlPolicy) -> str | None:
    if not site.valid:
        return "disabled (valid: false)"
    for account in site.known:
        try:
            build_request(site, account, policy)
        except PolicyViolationError as e:
            return f"violates the URL policy: {e}"
        except (NotApplicableError, UsernameError):
            continue  # this account can't be probed; try the next one
        return None
    return None  # nothing probeable: per-username checks will report any policy problem


class SiteRegistry:
    def __init__(self, loaded: LoadedDataset, policy: UrlPolicy | None = None) -> None:
        self.loaded = loaded
        self.policy = policy or UrlPolicy(HostAllowlist.from_sites(loaded.dataset.sites))
        ids = effective_site_ids(loaded.dataset.sites)  # validated unique by Dataset
        enabled: list[RegisteredSite] = []
        excluded: list[ExcludedSite] = []
        for sid, site in zip(ids, loaded.dataset.sites, strict=True):
            reason = _exclusion_reason(site, self.policy)
            if reason is None:
                enabled.append(RegisteredSite(sid, site))
            else:
                excluded.append(ExcludedSite(sid, site.name, site.cat, reason))
        self.sites: tuple[RegisteredSite, ...] = tuple(enabled)
        self.excluded: tuple[ExcludedSite, ...] = tuple(excluded)
        self._by_id = {s.id: s for s in enabled}
        self._by_category: dict[Category, tuple[RegisteredSite, ...]] = {
            cat: tuple(s for s in enabled if s.category is cat) for cat in Category
        }

    @classmethod
    def from_path(
        cls,
        path: str | Path,
        *,
        expected_sha256: str | None = None,
        policy: UrlPolicy | None = None,
    ) -> "SiteRegistry":
        return cls(load_dataset(path, expected_sha256=expected_sha256), policy)

    @property
    def sha256(self) -> str:
        return self.loaded.sha256

    @property
    def version(self) -> str:
        return self.loaded.version

    def get(self, sid: str) -> RegisteredSite:
        """Raises KeyError for unknown or excluded IDs."""
        return self._by_id[sid]

    def by_category(self, category: Category) -> tuple[RegisteredSite, ...]:
        return self._by_category[category]

    def category_counts(self) -> dict[Category, int]:
        return {cat: len(sites) for cat, sites in self._by_category.items() if sites}

    def select(
        self, categories: Iterable[Category] | None = None, *, include_nsfw: bool = False
    ) -> tuple[RegisteredSite, ...]:
        """Enabled sites in dataset order. No categories = all, minus NSFW unless opted in;
        naming the NSFW category explicitly is itself an opt-in."""
        if categories is None:
            wanted = set(Category) if include_nsfw else set(Category) - {Category.NSFW}
        else:
            wanted = set(categories)
        return tuple(s for s in self.sites if s.category in wanted)
