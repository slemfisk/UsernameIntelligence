"""Dataset loading: JSON Schema validation, Pydantic validation, checksum/version.

CLI (also used by CI):
    python -m username_intel.dataset validate data/sites.json [--sha256 HEX]
    python -m username_intel.dataset schema data/schema.json
"""

import argparse
import hashlib
import io
import json
import sys
from collections.abc import Sequence
from contextlib import suppress
from dataclasses import dataclass
from functools import cache
from pathlib import Path
from typing import Any

from jsonschema import Draft202012Validator
from pydantic import ValidationError

from username_intel.models import Dataset

SCHEMA_DIALECT = "https://json-schema.org/draft/2020-12/schema"


MAX_DATASET_BYTES = 32 * 1024 * 1024
"""WhatsMyName's full dataset is under 1 MiB; anything this large is not a site list."""


class DatasetError(Exception):
    """The dataset file is unreadable or invalid. ``errors`` lists every problem."""

    def __init__(self, path: Path, errors: Sequence[str]) -> None:
        self.path = path
        self.errors = list(errors)
        lines = "\n".join(f"  - {e}" for e in self.errors)
        super().__init__(f"{path}: {len(self.errors)} error(s)\n{lines}")


class ChecksumMismatchError(DatasetError):
    """The dataset content does not match the pinned checksum."""


@dataclass(frozen=True, slots=True)
class LoadedDataset:
    dataset: Dataset
    path: Path
    sha256: str
    """SHA-256 of the canonical JSON content (independent of formatting/line endings)."""
    warnings: tuple[str, ...]

    @property
    def version(self) -> str:
        """Short content-addressed version, e.g. for export metadata."""
        return self.sha256[:12]


def json_schema() -> dict[str, Any]:
    """The JSON Schema for dataset files, generated from the Pydantic models."""
    return {"$schema": SCHEMA_DIALECT, **Dataset.model_json_schema()}


@cache
def _validator() -> Draft202012Validator:
    return Draft202012Validator(json_schema())


def checksum(data: object) -> str:
    """SHA-256 over canonical JSON: sorted keys, compact separators, UTF-8."""
    canonical = json.dumps(data, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def _where(data: Any, loc: Sequence[str | int]) -> str:
    path = "".join(f"[{p}]" if isinstance(p, int) else f".{p}" for p in loc).lstrip(".")
    if len(loc) >= 2 and loc[0] == "sites" and isinstance(loc[1], int):
        with suppress(KeyError, IndexError, TypeError):  # site without a usable name
            path = path.replace(
                f"sites[{loc[1]}]", f"sites[{loc[1]}] ({data['sites'][loc[1]]['name']})", 1
            )
    return path or "<root>"


def schema_errors(data: Any) -> list[str]:
    """All JSON Schema violations in parsed dataset data (empty list = valid)."""
    return [
        f"{_where(data, list(e.absolute_path))}: {e.message}"
        for e in _validator().iter_errors(data)
    ]


def _no_duplicate_keys(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    obj: dict[str, Any] = {}
    for key, value in pairs:
        if key in obj:
            raise ValueError(f"duplicate key {key!r}")
        obj[key] = value
    return obj


def load_dataset(path: str | Path, *, expected_sha256: str | None = None) -> LoadedDataset:
    """Load and fully validate a dataset file. Raises ``DatasetError`` on any problem."""
    path = Path(path)
    try:
        raw = path.read_bytes()
        if len(raw) > MAX_DATASET_BYTES:
            raise DatasetError(path, [f"larger than {MAX_DATASET_BYTES} bytes"])
        text = raw.decode("utf-8-sig")  # tolerate a BOM from Windows editors
        data = json.loads(text, object_pairs_hook=_no_duplicate_keys)
    except RecursionError as e:  # absurd nesting: bounded by the interpreter, refused here
        raise DatasetError(path, ["not valid JSON: nested too deeply"]) from e
    except ValueError as e:  # covers UnicodeDecodeError and JSONDecodeError
        raise DatasetError(path, [f"not valid UTF-8 JSON: {e}"]) from e

    digest = checksum(data)
    if expected_sha256 is not None and digest != expected_sha256.strip().lower():
        raise ChecksumMismatchError(path, [f"sha256 is {digest}, expected {expected_sha256}"])

    errors = schema_errors(data)
    if errors:
        raise DatasetError(path, errors)
    try:
        dataset = Dataset.model_validate_json(text)
    except ValidationError as e:
        raise DatasetError(
            path, [f"{_where(data, err['loc'])}: {err['msg']}" for err in e.errors()]
        ) from e

    warnings = tuple(f"{site.name}: {w}" for site in dataset.sites for w in site.lint())
    return LoadedDataset(dataset=dataset, path=path, sha256=digest, warnings=warnings)


def main(argv: Sequence[str] | None = None) -> int:
    for stream in (sys.stdout, sys.stderr):  # Windows code pages can't encode every site name
        if isinstance(stream, io.TextIOWrapper):
            stream.reconfigure(errors="backslashreplace")

    parser = argparse.ArgumentParser(prog="python -m username_intel.dataset")
    sub = parser.add_subparsers(dest="command", required=True)
    validate = sub.add_parser("validate", help="validate a dataset file")
    validate.add_argument("path", type=Path)
    validate.add_argument("--sha256", help="fail unless the content has this checksum")
    schema = sub.add_parser("schema", help="write the generated JSON Schema")
    schema.add_argument("out", type=Path)
    args = parser.parse_args(argv)

    if args.command == "schema":
        out: Path = args.out
        out.write_text(
            json.dumps(json_schema(), indent=2, ensure_ascii=False) + "\n",
            encoding="utf-8",
            newline="\n",
        )
        print(f"wrote {out}")
        return 0

    try:
        loaded = load_dataset(args.path, expected_sha256=args.sha256)
    except DatasetError as e:
        print(e, file=sys.stderr)
        return 1
    for warning in loaded.warnings:
        print(f"warning: {warning}", file=sys.stderr)
    print(
        f"ok: {len(loaded.dataset.sites)} sites, {len(loaded.warnings)} warning(s), "
        f"version {loaded.version}, sha256 {loaded.sha256}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
