"""Loading, JSON Schema validation, checksum/versioning and the CLI."""

import hashlib
import json
from pathlib import Path
from typing import Any

import pytest

from username_intel.dataset import (
    ChecksumMismatchError,
    DatasetError,
    checksum,
    json_schema,
    load_dataset,
    main,
    schema_errors,
)

from factories import dataset, site, write

ROOT = Path(__file__).resolve().parents[1]


# --- committed files ----------------------------------------------------------------


def test_seed_dataset_is_valid() -> None:
    loaded = load_dataset(ROOT / "data" / "sites.json")
    assert [s.name for s in loaded.dataset.sites] == ["GitHub"]
    assert loaded.warnings == ()


def test_committed_schema_is_up_to_date() -> None:
    committed = json.loads((ROOT / "data" / "schema.json").read_text(encoding="utf-8"))
    assert committed == json_schema(), (
        "data/schema.json is stale: run python -m username_intel.dataset schema data/schema.json"
    )


# --- JSON Schema layer ----------------------------------------------------------------


def test_schema_accepts_valid_dataset() -> None:
    assert schema_errors(dataset()) == []


# Structural rules must be caught by the JSON Schema itself (for editors/CI tools), not only by
# Pydantic. Each case also must fail full loading.
STRUCTURAL_VIOLATIONS: list[tuple[str, dict[str, Any]]] = [
    ("missing e_code", {k: v for k, v in site().items() if k != "e_code"}),
    ("extra field", site(colour="red")),
    ("string code", site(e_code="200")),
    ("code range", site(m_code=600)),
    ("bad scheme", site(uri_check="ftp://x.test/{account}")),
    ("empty name", site(name="")),
    ("empty known", site(known=[])),
    ("duplicate known", site(known=["a", "a"])),
    ("bad category", site(cat="forums")),
    ("bad protection", site(protection=["recaptcha"])),
    ("empty headers", site(headers={})),
    ("bad rate", site(rate={"per_host_concurrency": 0})),
    ("bad status", site(status="dead")),
]


@pytest.mark.parametrize(
    "bad_site",
    [case for _, case in STRUCTURAL_VIOLATIONS],
    ids=[n for n, _ in STRUCTURAL_VIOLATIONS],
)
def test_schema_rejects_structural_violations(bad_site: dict[str, Any], tmp_path: Path) -> None:
    data = dataset(bad_site)
    assert schema_errors(data)
    with pytest.raises(DatasetError):
        load_dataset(write(tmp_path / "d.json", data))


def test_schema_error_names_path_and_site(tmp_path: Path) -> None:
    data = dataset(site(), site(name="GitLab", e_code="200"))
    with pytest.raises(DatasetError) as exc:
        load_dataset(write(tmp_path / "d.json", data))
    assert exc.value.errors == ["sites[1] (GitLab).e_code: '200' is not of type 'integer'"]


def test_schema_reports_all_errors(tmp_path: Path) -> None:
    data = dataset(site(e_code="200", cat="forums"))
    with pytest.raises(DatasetError) as exc:
        load_dataset(write(tmp_path / "d.json", data))
    assert len(exc.value.errors) == 2


# --- Pydantic layer (rules JSON Schema cannot express) ---------------------------------


def test_semantic_error_reported_with_site_name(tmp_path: Path) -> None:
    data = dataset(site(uri_check="https://x.test/"))
    with pytest.raises(DatasetError) as exc:
        load_dataset(write(tmp_path / "d.json", data))
    assert exc.value.errors[0].startswith("sites[0] (GitHub): Value error, uri_check must contain")


def test_dataset_level_error(tmp_path: Path) -> None:
    data = dataset(site(), site(name="GITHUB"))
    with pytest.raises(DatasetError, match="duplicate site names"):
        load_dataset(write(tmp_path / "d.json", data))


def test_warnings_surface_on_load(tmp_path: Path) -> None:
    loaded = load_dataset(write(tmp_path / "d.json", dataset(site(known=["torvalds"]))))
    assert loaded.warnings == ("GitHub: fewer than 2 known accounts",)


# --- parsing hazards ---------------------------------------------------------------------


def test_invalid_json(tmp_path: Path) -> None:
    path = tmp_path / "d.json"
    path.write_text('{"sites": [', encoding="utf-8")
    with pytest.raises(DatasetError, match="not valid UTF-8 JSON"):
        load_dataset(path)


def test_non_utf8_file(tmp_path: Path) -> None:
    path = tmp_path / "d.json"
    path.write_bytes(json.dumps(dataset(site(name="Blå")), ensure_ascii=False).encode("cp1252"))
    with pytest.raises(DatasetError, match="not valid UTF-8 JSON"):
        load_dataset(path)


def test_duplicate_json_keys_rejected(tmp_path: Path) -> None:
    text = json.dumps(dataset()).replace('"e_code": 200', '"e_code": 200, "e_code": 404')
    path = tmp_path / "d.json"
    path.write_text(text, encoding="utf-8")
    with pytest.raises(DatasetError, match="duplicate key 'e_code'"):
        load_dataset(path)


def test_missing_file_raises_os_error(tmp_path: Path) -> None:
    with pytest.raises(FileNotFoundError):
        load_dataset(tmp_path / "missing.json")


# --- checksum / versioning -----------------------------------------------------------------


def test_version_is_checksum_prefix(tmp_path: Path) -> None:
    loaded = load_dataset(write(tmp_path / "d.json", dataset()))
    assert len(loaded.sha256) == 64
    assert int(loaded.sha256, 16) >= 0
    assert loaded.version == loaded.sha256[:12]
    assert loaded.sha256 == checksum(dataset())


def test_checksum_ignores_formatting_line_endings_and_bom(tmp_path: Path) -> None:
    data = dataset()
    compact = write(tmp_path / "a.json", data, separators=(",", ":"))
    pretty = write(tmp_path / "b.json", data, indent=4, sort_keys=True)
    crlf_bom = tmp_path / "c.json"
    crlf_bom.write_bytes(
        b"\xef\xbb\xbf" + json.dumps(data, indent=2).replace("\n", "\r\n").encode()
    )
    digests = {load_dataset(p).sha256 for p in (compact, pretty, crlf_bom)}
    assert len(digests) == 1


def test_checksum_ignores_key_order() -> None:
    assert checksum({"a": 1, "b": 2}) == checksum({"b": 2, "a": 1})


def test_checksum_changes_with_content() -> None:
    assert checksum(dataset()) != checksum(dataset(site(m_string="404")))


def test_checksum_unicode_is_utf8_not_escaped() -> None:
    assert checksum("å") == hashlib.sha256('"å"'.encode()).hexdigest()


def test_pinned_checksum_matches(tmp_path: Path) -> None:
    path = write(tmp_path / "d.json", dataset())
    pinned = checksum(dataset()).upper()  # case-insensitive
    assert load_dataset(path, expected_sha256=pinned).sha256 == pinned.lower()


def test_pinned_checksum_mismatch(tmp_path: Path) -> None:
    path = write(tmp_path / "d.json", dataset())
    with pytest.raises(ChecksumMismatchError, match="expected 0000"):
        load_dataset(path, expected_sha256="0" * 64)


# --- CLI ------------------------------------------------------------------------------------


def test_cli_validate_ok(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    path = write(tmp_path / "d.json", dataset(site(known=["torvalds"])))
    assert main(["validate", str(path)]) == 0
    out, err = capsys.readouterr()
    assert out.startswith("ok: 1 sites, 1 warning(s), version ")
    assert "warning: GitHub: fewer than 2 known accounts" in err


def test_cli_validate_invalid(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    path = write(tmp_path / "d.json", dataset(site(e_code="200")))
    assert main(["validate", str(path)]) == 1
    assert "e_code" in capsys.readouterr().err


def test_cli_validate_checksum_mismatch(tmp_path: Path) -> None:
    path = write(tmp_path / "d.json", dataset())
    assert main(["validate", str(path), "--sha256", "0" * 64]) == 1


def test_cli_writes_schema_with_lf(tmp_path: Path) -> None:
    out = tmp_path / "schema.json"
    assert main(["schema", str(out)]) == 0
    assert b"\r\n" not in out.read_bytes()
    assert json.loads(out.read_text(encoding="utf-8")) == json_schema()
