import asyncio
import csv
import io
import json
import time
from pathlib import Path
from typing import Any

import pytest

from username_intel.dataset import checksum
from username_intel.engine.common import Verdict
from username_intel.engine.transport import Fetcher
from username_intel.engine.url_policy import UrlPolicy
from username_intel.scan.export import (
    CSV_COLUMNS,
    REPORT_FORMAT,
    ScanReport,
    build_report,
    load_report,
    sanitize,
    to_csv,
    to_json,
    write_csv,
    write_json,
)
from username_intel.scan.job import ScanConfig, ScanJob
from username_intel.scan.registry import SiteRegistry
from username_intel.scan.results import JobState
from username_intel.scan.runner import ScanRunner

from factories import dataset, site, write
from mock_server import Handler, MockServer

pytestmark = pytest.mark.anyio

SECRET_BODY = b"SECRET_BODY_MARKER"
SECRET_COOKIE = "SECRET_COOKIE_VALUE"
SECRET_TOKEN = "SECRET_TOKEN_VALUE"


def leaky(h: Handler) -> None:
    """A site whose responses contain things that must never reach an export."""
    name = h.path.rsplit("/", 1)[-1]
    cookie = {"Set-Cookie": f"sid={SECRET_COOKIE}", "Content-Type": "application/json"}
    if name == "alice":
        h.reply(200, b'{"login": "alice", "note": "' + SECRET_BODY + b'"}', cookie)
    elif name == "bob":
        h.reply(302, b"", {"Location": f"/login?next=/u/bob&token={SECRET_TOKEN}"})
    else:
        h.reply(404, b'{"message": "Not Found", "x": "' + SECRET_BODY + b'"}', cookie)


@pytest.fixture
async def job_and_data(
    server: MockServer, tmp_path: Path, policy: UrlPolicy, fetcher: Fetcher
) -> tuple[ScanJob, dict[str, Any]]:
    server.routes["/u/*"] = leaky
    server.routes["/l/*"] = leaky
    data = dataset(
        site(
            name="Leaky",
            uri_check=f"https://mock.test:{server.port}/u/{{account}}",
            uri_pretty=f"https://mock.test:{server.port}/profile/{{account}}",
            e_string='"login":',
            m_string='"message": "Not Found"',
        ),
        site(
            name="Lowercase Only",
            cat="social",
            uri_check=f"https://mock.test:{server.port}/l/{{account}}",
            uri_pretty=None,
            charset="^[a-z]+$",
            known=["torvalds", "octocat"],
        ),
    )
    registry = SiteRegistry.from_path(write(tmp_path / "d.json", data), policy=policy)
    config = ScanConfig(usernames=("alice", "bob", "carol", "=HYPERLINK1"))
    job = await ScanRunner(registry, fetcher).run(config)
    return job, data


async def test_report_contents(job_and_data: tuple[ScanJob, dict[str, Any]]) -> None:
    job, data = job_and_data
    report = build_report(job)
    assert report.format == REPORT_FORMAT
    assert report.job_id == job.id
    assert report.state is JobState.COMPLETED
    assert report.dataset_sha256 == checksum(data)
    assert report.dataset_version == report.dataset_sha256[:12]
    assert report.config.usernames == ("alice", "bob", "carol", "=HYPERLINK1")
    assert report.total == 8
    assert report.completed == 8
    assert report.skipped_count == 1  # "Lowercase Only" can't hold "=HYPERLINK1"
    assert report.skipped[0].username == "=HYPERLINK1"
    verdicts = {(r.site_id, r.username): r.verdict for r in report.results}
    assert verdicts[("leaky", "alice")] is Verdict.FOUND
    assert verdicts[("leaky", "bob")] is Verdict.BLOCKED  # login redirect stays blocked
    assert verdicts[("leaky", "carol")] is Verdict.NOT_FOUND
    alice = next(r for r in report.results if (r.site_id, r.username) == ("leaky", "alice"))
    assert alice.http_status == 200
    assert alice.url is not None
    assert alice.url.endswith("/profile/alice")
    assert {e.signal for e in alice.evidence} == {
        "status_matches_e_code",
        "e_string_json_structural",
    }
    assert all(e.effect == "supports" for e in alice.evidence)
    assert "same person" in report.disclaimer


async def test_exports_contain_no_bodies_cookies_or_tokens(
    job_and_data: tuple[ScanJob, dict[str, Any]],
) -> None:
    report = build_report(job_and_data[0])
    for text in (to_json(report), to_csv(report)):
        assert SECRET_BODY.decode() not in text
        assert SECRET_COOKIE not in text
        assert SECRET_TOKEN not in text
        assert "set-cookie" not in text.lower()
    bob = next(r for r in report.results if r.username == "bob" and r.site_id == "leaky")
    # Phase 8: detection drops the query before export (export's own "?[redacted]" sanitizing
    # still applies to anything else, see test_sanitize)
    assert "?" not in bob.reason
    assert "/login" in bob.reason


async def test_json_round_trip(
    job_and_data: tuple[ScanJob, dict[str, Any]], tmp_path: Path
) -> None:
    report = build_report(job_and_data[0])
    path = tmp_path / "scan.json"
    write_json(report, path)
    assert b"\r\n" not in path.read_bytes()
    assert load_report(path) == report
    raw = json.loads(path.read_text(encoding="utf-8"))
    assert raw["counts"] == {
        "found": 2, "not_found": 3, "unknown": 0, "blocked": 2, "error": 0,
    }  # fmt: skip


async def test_load_report_rejects_invalid_documents(tmp_path: Path) -> None:
    path = tmp_path / "bad.json"
    path.write_text('{"format": "something-else/9"}', encoding="utf-8")
    with pytest.raises(ValueError, match="format"):
        load_report(path)


async def test_csv_export(job_and_data: tuple[ScanJob, dict[str, Any]], tmp_path: Path) -> None:
    report = build_report(job_and_data[0])
    path = tmp_path / "scan.csv"
    write_csv(report, path)
    raw = path.read_bytes()
    assert raw.startswith(b"\xef\xbb\xbf")  # BOM for Excel
    rows = list(csv.DictReader(io.StringIO(raw.decode("utf-8-sig"))))
    assert tuple(rows[0].keys()) == CSV_COLUMNS
    assert len(rows) == len(report.results) + len(report.skipped)
    results = [r for r in rows if r["record_type"] == "result"]
    skipped = [r for r in rows if r["record_type"] == "skipped"]
    assert len(results) == 7
    assert len(skipped) == 1
    assert all(r["verdict"] == "" for r in skipped)  # skips are not verdicts
    assert {r["dataset_sha256"] for r in rows} == {report.dataset_sha256}
    assert {r["job_id"] for r in rows} == {report.job_id}
    alice = next(r for r in results if r["username"] == "alice")
    assert alice["verdict"] == "found"
    assert alice["http_status"] == "200"
    assert "e_string_json_structural(supports)" in alice["evidence"]


async def test_csv_neutralizes_formula_injection(
    job_and_data: tuple[ScanJob, dict[str, Any]],
) -> None:
    rows = list(csv.DictReader(io.StringIO(to_csv(build_report(job_and_data[0])))))
    names = {r["username"] for r in rows}
    assert "'=HYPERLINK1" in names
    assert "=HYPERLINK1" not in names


async def test_partial_report_of_cancelled_job(
    server: MockServer, tmp_path: Path, policy: UrlPolicy, fetcher: Fetcher
) -> None:
    def hang(h: Handler) -> None:
        time.sleep(2)
        h.reply(200, b"{}")

    server.routes["/u/*"] = hang
    data = dataset(site(name="Slow", uri_check=f"https://mock.test:{server.port}/u/{{account}}"))
    registry = SiteRegistry.from_path(write(tmp_path / "d.json", data), policy=policy)
    job = ScanRunner(registry, fetcher).start(ScanConfig(usernames=("x",)))
    while server.hits("/u/x") == 0:
        await asyncio.sleep(0.01)
    job.cancel()
    await job.wait()
    report = build_report(job)
    assert report.state is JobState.CANCELLED
    assert (report.completed, report.total) == (0, 1)
    assert ScanReport.model_validate_json(to_json(report)) == report


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        (
            "redirect to https://x.test/login?token=abc",
            "redirect to https://x.test/login?[redacted]",
        ),
        ("see https://x.test/a#frag", "see https://x.test/a?[redacted]"),
        ("no url here", "no url here"),
    ],
)
def test_sanitize(text: str, expected: str) -> None:
    assert sanitize(text) == expected


def test_sanitize_truncates() -> None:
    assert len(sanitize("x" * 500)) == 200
