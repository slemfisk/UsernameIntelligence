"""Builders for valid test data; tests override or delete single fields."""

import json
from pathlib import Path
from typing import Any

from username_intel.models import Category, Site


def site_model(**overrides: Any) -> Site:
    return Site.model_validate_json(json.dumps(site(**overrides)))


def site(**overrides: Any) -> dict[str, Any]:
    data: dict[str, Any] = {
        "name": "GitHub",
        "uri_check": "https://api.github.com/users/{account}",
        "uri_pretty": "https://github.com/{account}",
        "e_code": 200,
        "e_string": '"login":',
        "m_code": 404,
        "m_string": "Not Found",
        "known": ["torvalds", "octocat"],
        "cat": "coding",
    }
    data.update(overrides)
    return data


def dataset(*sites: dict[str, Any], **overrides: Any) -> dict[str, Any]:
    data: dict[str, Any] = {
        "license": ["test license"],
        "authors": ["tester"],
        "categories": [c.value for c in Category],
        "sites": list(sites) if sites else [site()],
    }
    data.update(overrides)
    return data


def write(path: Path, data: Any, **dumps_kwargs: Any) -> Path:
    path.write_text(json.dumps(data, **dumps_kwargs), encoding="utf-8")
    return path
