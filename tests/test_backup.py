"""Phase 7: WAL-consistent backup/restore, integrity checks, migration backups, file
permissions and disk-full behavior (temporary files only)."""

import asyncio
import os
import shutil
import sqlite3
import stat
from pathlib import Path

import aiosqlite
import pytest

import username_intel.cli as cli
from username_intel.scan.events import EventType
from username_intel.scan.registry import SiteRegistry
from username_intel.scan.results import JobState
from username_intel.storage.backup import (
    backup_database,
    check_database,
    read_last_backup,
    restore_database,
)
from username_intel.storage.database import Database
from username_intel.storage.errors import DatabaseCorruptError, DiskFullError, StorageError
from username_intel.storage.migrations import LATEST_VERSION, apply_migrations
from username_intel.storage.repository import Repository

from api_support import Api
from factories import dataset, site, write
from test_storage import event, finish, record, result

pytestmark = pytest.mark.anyio


@pytest.fixture
def registry(tmp_path: Path) -> SiteRegistry:
    return SiteRegistry.from_path(write(tmp_path / "sites.json", dataset(site())))


def count(path: Path, sql: str) -> int:
    conn = sqlite3.connect(path)
    try:
        return int(conn.execute(sql).fetchone()[0])
    except sqlite3.DatabaseError:
        return 0
    finally:
        conn.close()


async def add_job(repo: Repository, registry: SiteRegistry, *, done: bool) -> str:
    job = record(registry)
    await repo.create_job(job, [event(job.job_id, 1, EventType.JOB_STARTED)])
    await repo.flush_job(
        job.job_id,
        results=[(i, result(site_id=f"site{i}")) for i in range(1, 4)],
        events=[event(job.job_id, 2), event(job.job_id, 3)],
    )
    if done:
        await finish(repo, job, JobState.COMPLETED)
    return job.job_id


async def test_backup_while_writing_then_restore_elsewhere(
    tmp_path: Path, registry: SiteRegistry
) -> None:
    live = tmp_path / "live" / "jobs.db"
    db = await Database.open(live)
    repo = Repository(db)
    await repo.register_dataset(registry)
    done = await add_job(repo, registry, done=True)
    running = await add_job(repo, registry, done=False)

    # the committed rows still live in the WAL: copying only the main file loses them
    assert Path(f"{live}-wal").stat().st_size > 0
    raw = tmp_path / "raw-copy.db"
    shutil.copyfile(live, raw)
    assert count(raw, "SELECT count(*) FROM jobs") < 2

    info = await asyncio.to_thread(backup_database, live, tmp_path / "backups" / "b1.db")
    assert (info.jobs, info.results, info.schema_version) == (2, 6, LATEST_VERSION)
    assert read_last_backup(live) == info

    later = await add_job(repo, registry, done=True)  # the API keeps writing after the backup
    await db.close()

    restored = tmp_path / "restore-test" / "jobs.db"  # never the live file
    restore_database(Path(info.path), restored)
    assert check_database(restored) == []
    copy = await Database.open(restored)
    try:
        jobs = {r[0] for r in await copy.fetchall("SELECT job_id FROM jobs")}
        assert jobs == {done, running}  # the post-backup job is not in the backup
        assert later not in jobs
        for job_id in (done, running):
            rows = await copy.fetchall("SELECT count(*) FROM results WHERE job_id = ?", (job_id,))
            evs = await copy.fetchall("SELECT count(*) FROM job_events WHERE job_id = ?", (job_id,))
            assert (rows[0][0], evs[0][0]) == (3, 3)
    finally:
        await copy.close()
    assert count(live, "SELECT count(*) FROM jobs") == 3  # the live database is untouched
    assert check_database(live) == []


async def test_restore_refuses_existing_target_unless_forced(
    tmp_path: Path, registry: SiteRegistry
) -> None:
    src = tmp_path / "a.db"
    db = await Database.open(src)
    await Repository(db).register_dataset(registry)
    await add_job(Repository(db), registry, done=True)
    await db.close()
    backup = tmp_path / "a.bak"
    backup_database(src, backup)

    target = tmp_path / "target.db"
    target.write_bytes(b"existing")
    Path(f"{target}-wal").write_bytes(b"stale wal")
    with pytest.raises(StorageError, match="--force"):
        restore_database(backup, target)
    assert target.read_bytes() == b"existing"

    restore_database(backup, target, force=True)
    assert not Path(f"{target}-wal").exists()  # a stale WAL is never replayed into the restore
    assert count(target, "SELECT count(*) FROM jobs") == 1


async def test_unwritable_destination_is_a_storage_error(tmp_path: Path) -> None:
    src = tmp_path / "a.db"
    await (await Database.open(src)).close()
    blocker = tmp_path / "not-a-dir"
    blocker.write_bytes(b"")  # a file where the destination's parent directory should be
    with pytest.raises(StorageError, match="cannot write"):
        backup_database(src, blocker / "b.db")
    with pytest.raises(StorageError, match="cannot write"):
        restore_database(src, blocker / "c.db")


async def test_corrupt_backup_is_refused_and_target_kept(tmp_path: Path) -> None:
    bad = tmp_path / "bad.bak"
    bad.write_bytes(b"SQLite format 3\x00" + b"\x13" * 4096)
    target = tmp_path / "keep.db"
    target.write_bytes(b"keep me")
    with pytest.raises(DatabaseCorruptError):
        restore_database(bad, target, force=True)
    assert target.read_bytes() == b"keep me"
    assert check_database(bad) != []


async def test_backup_refuses_to_overwrite(tmp_path: Path) -> None:
    src = tmp_path / "a.db"
    await (await Database.open(src)).close()
    dest = tmp_path / "exists.bak"
    dest.write_bytes(b"x")
    with pytest.raises(StorageError, match="already exists"):
        backup_database(src, dest)
    with pytest.raises(StorageError, match="different file"):
        backup_database(src, src)
    assert not (tmp_path / "exists.bak.partial").exists()


async def test_migration_keeps_a_verified_backup(tmp_path: Path, registry: SiteRegistry) -> None:
    path = tmp_path / "old.db"
    async with aiosqlite.connect(path, isolation_level=None) as conn:
        await apply_migrations(conn, target=1)
        await conn.execute(
            "INSERT INTO dataset_versions VALUES (?, ?, 't', '{}')",
            (registry.sha256, registry.version),
        )
    db = await Database.open(path)
    await db.close()
    (backup,) = tmp_path.glob(f"old.db.pre-v{LATEST_VERSION}-*.bak")
    assert check_database(backup) == []
    assert count(backup, "PRAGMA user_version") == 1
    assert count(backup, "SELECT count(*) FROM dataset_versions") == 1


async def test_fresh_database_needs_no_migration_backup(tmp_path: Path) -> None:
    await (await Database.open(tmp_path / "new.db")).close()
    assert list(tmp_path.glob("*.bak")) == []


@pytest.mark.skipif(os.name != "posix", reason="POSIX permission bits")
async def test_database_files_are_owner_only(tmp_path: Path) -> None:
    path = tmp_path / "data" / "jobs.db"
    db = await Database.open(path)
    await db.close()
    assert stat.S_IMODE(path.parent.stat().st_mode) == 0o700
    for f in (path, Path(f"{path}-wal"), Path(f"{path}-shm")):
        if f.exists():
            assert stat.S_IMODE(f.stat().st_mode) & 0o077 == 0, f
    path.chmod(0o644)
    await (await Database.open(path)).close()  # reopening repairs loose permissions
    assert stat.S_IMODE(path.stat().st_mode) == 0o600


async def fill_until_full(db: Database, repo: Repository, registry: SiteRegistry) -> None:
    async with db.transaction() as conn:  # a tiny page limit stands in for a full disk
        rows = list(await conn.execute_fetchall("PRAGMA page_count"))
        await conn.execute(f"PRAGMA max_page_count = {int(rows[0][0]) + 2}")
    for _ in range(200):
        await repo.create_job(record(registry), [])


async def test_disk_full_is_reported_as_such_and_rolled_back(
    tmp_path: Path, registry: SiteRegistry
) -> None:
    db = await Database.open(tmp_path / "full.db")
    repo = Repository(db)
    await repo.register_dataset(registry)
    try:
        with pytest.raises(DiskFullError):
            await fill_until_full(db, repo, registry)
        before = await db.fetchall("SELECT count(*) FROM jobs")
        with pytest.raises(DiskFullError):
            await repo.create_job(record(registry), [])
        assert await db.fetchall("SELECT count(*) FROM jobs") == before  # nothing half-written
        assert (await db.fetchall("PRAGMA quick_check"))[0][0] == "ok"
    finally:
        await db.close()


async def test_api_answers_507_when_the_disk_is_full(
    api: Api, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The repository test above proves SQLITE_FULL becomes DiskFullError; here the API's
    mapping: 507 storage_full, nothing reserved, and new jobs refused up front afterwards."""
    jobs = api.services.jobs

    async def full(*_: object) -> None:
        raise DiskFullError("the database or disk is full")

    monkeypatch.setattr(jobs.repo, "create_job", full)
    response = await api.create()
    assert response.status_code == 507
    assert response.json()["error"]["code"] == "storage_full"
    assert jobs.storage_full
    assert jobs.active_count() == 0
    monkeypatch.undo()
    assert (await api.create()).status_code == 507  # refused before touching storage
    await jobs.run_maintenance()  # space is fine again: maintenance lifts the refusal
    assert (await api.create()).status_code == 201


# --- CLI -----------------------------------------------------------------------------------


def test_cli_backup_check_restore(
    tmp_path: Path, registry: SiteRegistry, capsys: pytest.CaptureFixture[str]
) -> None:
    live = tmp_path / "jobs.db"

    async def populate() -> None:
        db = await Database.open(live)
        try:
            await Repository(db).register_dataset(registry)
            await add_job(Repository(db), registry, done=True)
        finally:
            await db.close()

    asyncio.run(populate())  # the CLI runs its own event loop, so this test is synchronous

    def run(*argv: str) -> tuple[int, str, str]:
        code = cli.main(list(argv))
        out, err = capsys.readouterr()
        return code, out, err

    assert run("db", "check", "--database", str(live))[0] == 0
    code, out, _ = run("db", "backup", "--database", str(live), str(tmp_path / "b.db"))
    assert code == 0
    assert "1 jobs, 3 results" in out
    assert "integrity ok" in out
    code, _, err = run("db", "restore", "--database", str(live), str(tmp_path / "b.db"))
    assert code == 1
    assert "--force" in err
    other = tmp_path / "elsewhere" / "jobs.db"
    code, out, _ = run("db", "restore", "--database", str(other), str(tmp_path / "b.db"))
    assert code == 0
    assert "1 jobs" in out

    junk = tmp_path / "junk.db"
    junk.write_bytes(b"SQLite format 3\x00" + b"\x13" * 4096)
    code, _, err = run("db", "check", "--database", str(junk))
    assert code == 1


# --- deploy/backup.sh (Phase 10): retention, plaintext cleanup, checksum; no Docker needed ---


@pytest.mark.skipif(shutil.which("sh") is None, reason="needs a POSIX shell")
def test_backup_script_encrypts_cleans_up_and_keeps_the_newest(tmp_path: Path) -> None:
    import subprocess

    log = tmp_path / "compose.log"
    fake_compose = tmp_path / "compose.sh"  # stands in for `docker compose`
    fake_compose.write_text(
        f'echo "$*" >> "{log.as_posix()}"\n'
        'case "$*" in *" cat "*) printf "SQLite format 3 plaintext" ;; esac\n',
        encoding="utf-8",
    )
    fake_age = tmp_path / "age.sh"  # stands in for `age -r RECIPIENT`: marks the stream
    fake_age.write_text('printf "age-encryption.org/v1\n"; cat\n', encoding="utf-8")
    dest = tmp_path / "offhost"
    dest.mkdir()
    for stamp in ("20260101T000000Z", "20260102T000000Z", "20260103T000000Z"):
        (dest / f"username-intel-{stamp}.db.age").write_text("old")
        (dest / f"username-intel-{stamp}.db.age.sha256").write_text("old")
    (dest / "unrelated.txt").write_text("kept")
    env = os.environ | {
        "AGE_RECIPIENT": "age1test",
        "AGE": f"sh {fake_age.as_posix()}",
        "COMPOSE": f"sh {fake_compose.as_posix()}",
        "BACKUP_KEEP": "2",
    }
    out = subprocess.run(
        ["sh", "deploy/backup.sh", dest.as_posix()],
        env=env,
        capture_output=True,
        text=True,
        check=True,
    )
    assert "encrypted backup:" in out.stdout
    backups = sorted(p.name for p in dest.glob("*.db.age"))
    assert len(backups) == 2  # BACKUP_KEEP=2: the newest (this run) and one older
    assert "username-intel-20260103T000000Z.db.age" in backups
    newest = dest / backups[-1]
    assert newest.read_bytes().startswith(b"age-encryption.org/v1")
    assert (dest / f"{backups[-1]}.sha256").exists() or shutil.which("sha256sum") is None
    assert (dest / "unrelated.txt").exists()
    calls = log.read_text(encoding="utf-8")
    assert "db backup /data/backups/" in calls
    assert "db check --database /data/backups/" in calls
    assert "rm -f /data/backups/" in calls  # the in-volume plaintext copy is removed


@pytest.mark.skipif(shutil.which("sh") is None, reason="needs a POSIX shell")
def test_backup_script_fails_loudly(tmp_path: Path) -> None:
    import subprocess

    failing = tmp_path / "compose.sh"
    failing.write_text("exit 3\n", encoding="utf-8")
    env = os.environ | {"AGE_RECIPIENT": "age1test", "COMPOSE": f"sh {failing.as_posix()}"}
    result = subprocess.run(
        ["sh", "deploy/backup.sh", (tmp_path / "out").as_posix()],
        env=env,
        capture_output=True,
        check=False,
    )
    assert result.returncode != 0  # a timer/cron alert can rely on the exit status
    assert not list((tmp_path / "out").glob("*.age"))
