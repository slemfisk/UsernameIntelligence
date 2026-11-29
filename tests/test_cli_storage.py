"""CLI: db status/migrate/cleanup, jobs list/show/export, sites assign-ids (temp files only)."""

import asyncio
import csv
import io
import json
import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path

import aiosqlite
import pytest

import username_intel.cli as cli
from username_intel.engine.common import Verdict
from username_intel.models import Category
from username_intel.scan.export import Evidence, ReportConfig, ResultRow, ScanReport
from username_intel.scan.registry import SiteRegistry
from username_intel.scan.results import JobState
from username_intel.storage.database import Database
from username_intel.storage.migrations import LATEST_VERSION, apply_migrations
from username_intel.storage.models import JobRecord, JobUpdate
from username_intel.storage.repository import Repository

from factories import dataset, site, write

NOW = datetime.now(UTC)


def run(capsys: pytest.CaptureFixture[str], *argv: str) -> tuple[int, str, str]:
    code = cli.main(list(argv))
    out, err = capsys.readouterr()
    return code, out, err


def populate(db_path: Path, sites_path: Path, *, finished_days_ago: float = 0) -> dict[str, str]:
    """Two jobs (alice: completed, bob: running) written through the real repository."""

    async def go() -> dict[str, str]:
        db = await Database.open(db_path)
        try:
            repo = Repository(db)
            registry = SiteRegistry.from_path(sites_path)
            await repo.register_dataset(registry)
            ids = {}
            for owner in ("alice", "bob"):
                job_id = uuid.uuid4().hex
                ids[owner] = job_id
                created = NOW - timedelta(days=finished_days_ago, minutes=1)
                await repo.create_job(
                    JobRecord(
                        job_id=job_id,
                        owner_id=owner,
                        state=JobState.RUNNING,
                        created_at=created,
                        started_at=created,
                        finished_at=None,
                        updated_at=created,
                        dataset_sha256=registry.sha256,
                        dataset_version=registry.version,
                        config=ReportConfig(
                            usernames=("=cmd", "alice"),
                            categories=None,
                            include_nsfw=False,
                            with_control=False,
                            concurrency=2,
                        ),
                        total=2,
                        schema_version=LATEST_VERSION,
                    )
                )
                rows = [
                    (
                        i,
                        ResultRow(
                            site_id="github",
                            site="GitHub",
                            category=Category.CODING,
                            username=name,
                            verdict=Verdict.FOUND if name == "alice" else Verdict.NOT_FOUND,
                            reason="status and existence signature match",
                            confidence=0.9,
                            confidence_level="high",
                            evidence=(
                                Evidence(
                                    signal="status_matches_e_code",
                                    effect="supports",
                                    weight=0.35,
                                    detail="HTTP 200",
                                ),
                            ),
                            http_status=200,
                            url=f"https://github.com/{name}",
                            attempts=1,
                            error_kind=None,
                            started_at=created,
                            finished_at=created,
                        ),
                    )
                    for i, name in enumerate(("alice", "=cmd"))
                ]
                await repo.insert_results_batch(job_id, rows)
            await repo.update_job_state(
                ids["alice"],
                JobUpdate(
                    state=JobState.COMPLETED, finished_at=NOW - timedelta(days=finished_days_ago)
                ),
            )
            return ids
        finally:
            await db.close()

    return asyncio.run(go())


@pytest.fixture
def sites_path(tmp_path: Path) -> Path:
    return write(
        tmp_path / "sites.json",
        dataset(site(), site(name="Other Site", uri_check="https://other.test/{account}")),
    )


@pytest.fixture
def db_path(tmp_path: Path) -> Path:
    return tmp_path / "jobs.db"


def test_db_status_without_database(capsys: pytest.CaptureFixture[str], db_path: Path) -> None:
    code, _, err = run(capsys, "db", "status", "--database", str(db_path))
    assert code == 1
    assert "no database" in err
    assert not db_path.exists()  # status never creates one


def test_db_migrate_creates_and_reports(capsys: pytest.CaptureFixture[str], db_path: Path) -> None:
    code, out, _ = run(capsys, "db", "migrate", "--database", str(db_path))
    assert code == 0
    assert f"migrated schema v0 -> v{LATEST_VERSION}" in out
    code, out, _ = run(capsys, "db", "migrate", "--database", str(db_path))
    assert f"schema v{LATEST_VERSION} is current" in out


def test_db_migrate_upgrades_an_old_schema(
    capsys: pytest.CaptureFixture[str], db_path: Path
) -> None:
    async def make_v1() -> None:
        conn = await aiosqlite.connect(db_path, isolation_level=None)
        await apply_migrations(conn, target=1)
        await conn.close()

    asyncio.run(make_v1())
    code, out, _ = run(capsys, "db", "migrate", "--database", str(db_path))
    assert code == 0
    assert f"migrated schema v1 -> v{LATEST_VERSION}" in out


def test_db_status(capsys: pytest.CaptureFixture[str], db_path: Path, sites_path: Path) -> None:
    populate(db_path, sites_path)
    code, out, _ = run(capsys, "db", "status", "--database", str(db_path))
    assert code == 0
    assert f"schema v{LATEST_VERSION}" in out
    assert "jobs: 2 (completed 1, running 1)" in out
    code, out, _ = run(capsys, "db", "status", "--database", str(db_path), "--json")
    stats = json.loads(out)
    assert (stats["jobs"], stats["results"], stats["site_identities"]) == (2, 4, 2)


def test_database_path_from_environment(
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
    db_path: Path,
    sites_path: Path,
) -> None:
    populate(db_path, sites_path)
    monkeypatch.setenv("USERNAME_INTEL_DATABASE", str(db_path))
    code, out, _ = run(capsys, "db", "status")
    assert code == 0
    assert str(db_path) in out


def test_jobs_list_show_and_owner_filter(
    capsys: pytest.CaptureFixture[str], db_path: Path, sites_path: Path
) -> None:
    ids = populate(db_path, sites_path)
    code, out, err = run(capsys, "jobs", "list", "--database", str(db_path))
    assert code == 0
    assert {line.split("\t")[0] for line in out.splitlines()} == set(ids.values())
    assert "2 of 2 job(s)" in err
    _, out, _ = run(capsys, "jobs", "list", "--database", str(db_path), "--owner", "bob")
    assert [line.split("\t")[0] for line in out.splitlines()] == [ids["bob"]]
    _, out, _ = run(capsys, "jobs", "list", "--database", str(db_path), "--state", "completed")
    assert [line.split("\t")[0] for line in out.splitlines()] == [ids["alice"]]
    code, out, _ = run(capsys, "jobs", "show", ids["alice"], "--database", str(db_path))
    assert code == 0
    assert json.loads(out)["state"] == "completed"
    code, _, err = run(capsys, "jobs", "show", "f" * 32, "--database", str(db_path))
    assert code == 1
    assert "no job" in err


def test_jobs_export_reuses_report_format(
    capsys: pytest.CaptureFixture[str], db_path: Path, sites_path: Path, tmp_path: Path
) -> None:
    ids = populate(db_path, sites_path)
    code, out, _ = run(capsys, "jobs", "export", ids["alice"], "--database", str(db_path))
    assert code == 0
    report = ScanReport.model_validate_json(out)  # the same validated format as API exports
    assert (report.job_id, report.state, len(report.results)) == (
        ids["alice"],
        JobState.COMPLETED,
        2,
    )
    target = tmp_path / "out.csv"
    code, _, _ = run(
        capsys, "jobs", "export", ids["alice"], "--database", str(db_path), "--output", str(target)
    )
    assert code == 0
    raw = target.read_bytes()
    assert raw.startswith(b"\xef\xbb\xbf")
    rows = list(csv.DictReader(io.StringIO(raw.decode("utf-8-sig"))))
    assert {r["username"] for r in rows} == {"alice", "'=cmd"}  # formula injection still guarded


def test_db_cleanup_applies_retention_only_to_finished_jobs(
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
    db_path: Path,
    sites_path: Path,
) -> None:
    ids = populate(db_path, sites_path, finished_days_ago=10)
    monkeypatch.setenv("USERNAME_INTEL_STORAGE_RETENTION_SECONDS", str(86400))
    code, out, _ = run(capsys, "db", "cleanup", "--database", str(db_path), "--vacuum")
    assert code == 0
    assert out.startswith("deleted 1 job(s), 2 result(s)")
    assert "vacuumed" in out
    _, out, _ = run(capsys, "jobs", "list", "--database", str(db_path))
    assert [line.split("\t")[0] for line in out.splitlines()] == [ids["bob"]]  # running: kept


def test_storage_errors_are_one_line(capsys: pytest.CaptureFixture[str], db_path: Path) -> None:
    db_path.write_bytes(b"not a database" * 200)
    for argv in (["db", "status"], ["jobs", "list"], ["db", "cleanup"]):
        code, _, err = run(capsys, *argv, "--database", str(db_path))
        assert code == 1
        assert err.startswith("storage error:")
        assert "Traceback" not in err


def test_invalid_storage_setting(
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
    db_path: Path,
    sites_path: Path,
) -> None:
    populate(db_path, sites_path)
    monkeypatch.setenv("USERNAME_INTEL_STORAGE_RETENTION_SECONDS", "forever")
    with pytest.raises(ValueError, match="retention_seconds"):
        cli.main(["db", "cleanup", "--database", str(db_path)])


# --- stable site IDs -----------------------------------------------------------------------------


def test_assign_ids_freezes_current_ids(capsys: pytest.CaptureFixture[str], tmp_path: Path) -> None:
    source = write(
        tmp_path / "in.json",
        dataset(
            site(name="GitHub"),
            site(id="custom-id", name="Kept As Is", uri_check="https://kept.test/{account}"),
            site(name="Чатовка.net", uri_check="https://chat.test/{account}"),
        ),
    )
    before = [s.id for s in SiteRegistry.from_path(source).sites]
    target = tmp_path / "out.json"
    code, out, _ = run(
        capsys, "sites", "assign-ids", "--dataset", str(source), "--output", str(target)
    )
    assert code == 0
    assert "2 explicit id(s) added" in out
    frozen = json.loads(target.read_text(encoding="utf-8"))
    assert [s["id"] for s in frozen["sites"]] == before
    assert all(next(iter(s)) == "id" for s in frozen["sites"] if s["id"] != "custom-id")
    assert [s.id for s in SiteRegistry.from_path(target).sites] == before

    # after freezing, a rename keeps the identity
    frozen["sites"][0]["name"] = "GitHub Enterprise"
    renamed = write(tmp_path / "renamed.json", frozen)
    assert [s.id for s in SiteRegistry.from_path(renamed).sites] == before
