"""CLI tests. ``scan`` runs end-to-end against the local mock server through two seams."""

import argparse
import csv
import io
import json
import ssl
from pathlib import Path

import pytest

import username_intel.cli as cli
from username_intel.engine.scheduler import HostLimits, Scheduler
from username_intel.engine.transport import Fetcher
from username_intel.engine.url_policy import UrlPolicy
from username_intel.scan.export import load_report
from username_intel.scan.registry import SiteRegistry

from conftest import FAST
from factories import dataset, site, write
from mock_server import FakeDns, Handler, MockServer

ROOT = Path(__file__).resolve().parents[1]
SEED = str(ROOT / "data" / "sites.json")


def run(capsys: pytest.CaptureFixture[str], *argv: str) -> tuple[int, str, str]:
    code = cli.main(list(argv))
    out, err = capsys.readouterr()
    return code, out, err


# --- version / sites ----------------------------------------------------------------------------


def test_version(capsys: pytest.CaptureFixture[str]) -> None:
    code, out, _ = run(capsys, "version", "--dataset", SEED)
    assert code == 0
    assert out.startswith("username-intel 0.1.0 (Python 3.")
    registry = SiteRegistry.from_path(SEED)
    assert f"version {registry.version} sha256 {registry.sha256}" in out


def test_version_without_dataset(capsys: pytest.CaptureFixture[str], tmp_path: Path) -> None:
    code, out, _ = run(capsys, "version", "--dataset", str(tmp_path / "missing.json"))
    assert code == 0
    assert "dataset: unavailable" in out


@pytest.fixture
def mixed_dataset(tmp_path: Path) -> Path:
    return write(
        tmp_path / "sites.json",
        dataset(
            site(name="GitHub"),
            site(name="Social", cat="social", uri_check="https://social.test/{account}"),
            site(name="Adult", cat="xx NSFW xx", uri_check="https://adult.test/{account}"),
            site(name="Old", uri_check="https://old.test/{account}", valid=False),
        ),
    )


def test_sites_list(capsys: pytest.CaptureFixture[str], mixed_dataset: Path) -> None:
    code, out, err = run(capsys, "sites", "list", "--dataset", str(mixed_dataset))
    assert code == 0
    assert out.splitlines() == ["github\tcoding\tGitHub", "social\tsocial\tSocial"]
    assert "2 site(s) selected, 3 enabled, 1 excluded" in err


def test_sites_list_filters(capsys: pytest.CaptureFixture[str], mixed_dataset: Path) -> None:
    _, out, _ = run(
        capsys, "sites", "list", "--dataset", str(mixed_dataset), "--category", "social"
    )
    assert out.splitlines() == ["social\tsocial\tSocial"]
    _, out, _ = run(capsys, "sites", "list", "--dataset", str(mixed_dataset), "--category", "nsfw")
    assert out.splitlines() == ["adult\txx NSFW xx\tAdult"]
    _, out, _ = run(capsys, "sites", "list", "--dataset", str(mixed_dataset), "--excluded")
    assert "old\tcoding\tOld\tEXCLUDED: disabled (valid: false)" in out


def test_sites_list_rejects_unknown_category(
    capsys: pytest.CaptureFixture[str], mixed_dataset: Path
) -> None:
    with pytest.raises(SystemExit) as exc:
        cli.main(["sites", "list", "--dataset", str(mixed_dataset), "--category", "forums"])
    assert exc.value.code == 2
    assert "unknown category 'forums'" in capsys.readouterr().err


def test_sites_validate(capsys: pytest.CaptureFixture[str], mixed_dataset: Path) -> None:
    code, out, err = run(capsys, "sites", "validate", "--dataset", str(mixed_dataset))
    assert code == 0
    assert out.startswith("ok: 4 sites (3 enabled, 1 excluded)")
    assert "excluded: Old: disabled" in err


def test_sites_validate_invalid_dataset(capsys: pytest.CaptureFixture[str], tmp_path: Path) -> None:
    bad = write(tmp_path / "bad.json", dataset(site(e_code="200")))
    code, _, err = run(capsys, "sites", "validate", "--dataset", str(bad))
    assert code == 1
    assert "e_code" in err


def test_pinned_checksum_mismatch(capsys: pytest.CaptureFixture[str]) -> None:
    code, _, err = run(capsys, "sites", "validate", "--dataset", SEED, "--sha256", "0" * 64)
    assert code == 1
    assert "expected" in err


# --- scan: input validation happens before any network work ---


@pytest.fixture
def no_network(monkeypatch: pytest.MonkeyPatch) -> None:
    def forbidden(_: SiteRegistry) -> Fetcher:
        raise AssertionError("network must not be touched")

    monkeypatch.setattr(cli, "_make_fetcher", forbidden)


@pytest.mark.usefixtures("no_network")
def test_scan_requires_purpose_confirmation(capsys: pytest.CaptureFixture[str]) -> None:
    code, _, err = run(capsys, "scan", "alice", "--dataset", SEED)
    assert code == 2
    assert "--confirm-lawful-basis" in err


@pytest.mark.usefixtures("no_network")
@pytest.mark.parametrize(
    "usernames", [["bad name"], ["ok", "nul\x00"], [f"u{i}" for i in range(11)]]
)
def test_scan_rejects_invalid_usernames(
    capsys: pytest.CaptureFixture[str], usernames: list[str]
) -> None:
    code, _, err = run(capsys, "scan", *usernames, "--dataset", SEED, "--confirm-lawful-basis")
    assert code == 2
    assert "invalid input: usernames" in err


@pytest.mark.usefixtures("no_network")
def test_scan_rejects_bad_concurrency(capsys: pytest.CaptureFixture[str]) -> None:
    code, _, err = run(
        capsys, "scan", "alice", "--dataset", SEED, "--confirm-lawful-basis", "--concurrency", "0"
    )
    assert code == 2
    assert "concurrency" in err


# --- scan end-to-end against the mock server ---


@pytest.fixture
def mock_scan(
    monkeypatch: pytest.MonkeyPatch,
    server: MockServer,
    policy: UrlPolicy,
    client_ssl: ssl.SSLContext,
    tmp_path: Path,
) -> Path:
    def users(h: Handler) -> None:
        name = h.path.rsplit("/", 1)[-1]
        if name == "alice":
            h.reply(200, b'{"login": "alice"}', {"Content-Type": "application/json"})
        else:
            h.reply(404, b'{"message": "Not Found"}', {"Content-Type": "application/json"})

    server.routes["/u/*"] = users
    path = write(
        tmp_path / "sites.json",
        dataset(
            site(
                name="Mock",
                uri_check=f"https://mock.test:{server.port}/u/{{account}}",
                uri_pretty=None,
            ),
            site(
                name="Mock Social",
                cat="social",
                uri_check=f"https://alt.test:{server.port}/u/{{account}}",
                uri_pretty=None,
            ),
        ),
    )

    def load(args: argparse.Namespace) -> SiteRegistry:
        return SiteRegistry.from_path(args.dataset, expected_sha256=args.sha256, policy=policy)

    def fetcher(registry: SiteRegistry) -> Fetcher:
        scheduler = Scheduler(global_limit=10, default_limits=HostLimits(5, 0))
        return Fetcher(registry.policy, scheduler, FAST, resolver=FakeDns(), ssl_context=client_ssl)

    monkeypatch.setattr(cli, "_load_registry", load)
    monkeypatch.setattr(cli, "_make_fetcher", fetcher)
    return path


def test_scan_prints_found_and_summary(capsys: pytest.CaptureFixture[str], mock_scan: Path) -> None:
    code, out, err = run(
        capsys, "scan", "alice", "bob", "--dataset", str(mock_scan), "--confirm-lawful-basis"
    )
    assert code == 0
    lines = out.splitlines()
    assert len(lines) == 2  # only found results by default
    assert all(line.startswith("found") for line in lines)
    assert "completed: 4/4 checks (found 2, not_found 2, unknown 0, blocked 0, error 0" in err
    assert "leads to verify" in err


def test_scan_category_and_json_report(
    capsys: pytest.CaptureFixture[str], mock_scan: Path, tmp_path: Path
) -> None:
    report_path = tmp_path / "out.json"
    code, _, _ = run(
        capsys,
        "scan", "alice", "--dataset", str(mock_scan), "--confirm-lawful-basis",
        "--category", "social", "--output", str(report_path),
    )  # fmt: skip
    assert code == 0
    report = load_report(report_path)
    assert [r.site_id for r in report.results] == ["mock-social"]
    assert report.dataset_sha256 == SiteRegistry.from_path(mock_scan).sha256


def test_scan_csv_report_and_export_round_trip(
    capsys: pytest.CaptureFixture[str], mock_scan: Path, tmp_path: Path
) -> None:
    json_path, csv_path = tmp_path / "scan.json", tmp_path / "scan.csv"
    args = ("scan", "alice", "bob", "--dataset", str(mock_scan), "--confirm-lawful-basis")
    assert run(capsys, *args, "--output", str(json_path))[0] == 0
    assert run(capsys, "export", str(json_path), "--output", str(csv_path))[0] == 0
    rows = list(csv.DictReader(io.StringIO(csv_path.read_text(encoding="utf-8-sig"))))
    assert len(rows) == 4
    assert {r["job_id"] for r in rows} == {load_report(json_path).job_id}

    code, out, _ = run(capsys, "export", str(json_path), "--format", "json")
    assert code == 0
    assert json.loads(out)["job_id"] == load_report(json_path).job_id


def test_scan_unmatched_category(capsys: pytest.CaptureFixture[str], mock_scan: Path) -> None:
    code, _, err = run(
        capsys, "scan", "alice", "--dataset", str(mock_scan), "--confirm-lawful-basis",
        "--category", "music",
    )  # fmt: skip
    assert code == 2
    assert "no enabled site" in err


def test_export_rejects_invalid_report(capsys: pytest.CaptureFixture[str], tmp_path: Path) -> None:
    bad = tmp_path / "bad.json"
    bad.write_text("{}", encoding="utf-8")
    code, _, err = run(capsys, "export", str(bad))
    assert code == 1
    assert "cannot read report" in err


def test_python_m_entry_point_exists() -> None:
    import importlib.util

    assert importlib.util.find_spec("username_intel.__main__") is not None
