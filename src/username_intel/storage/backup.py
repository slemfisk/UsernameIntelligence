"""Online backup, restore and integrity checks for the SQLite database.

Backups use SQLite's online backup API (``sqlite3.Connection.backup``) through a separate
read-only connection. That copies a consistent snapshot of every committed page, including
pages that still live only in the ``-wal`` file; copying ``*.db`` alone would miss them. The
API may keep writing during a backup.

Every backup is written to ``<dest>.partial``, integrity-checked, given owner-only
permissions, then renamed into place. A restore never touches the target until the backup has
passed its checks, and it refuses an existing target unless ``force`` is given (the operator
asserts that the API using it is stopped).
"""

import json
import os
import sqlite3
import stat
from contextlib import closing, suppress
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from pathlib import Path

from username_intel.storage.errors import DatabaseCorruptError, SchemaVersionError, StorageError
from username_intel.storage.migrations import LATEST_VERSION

SIDECARS = ("-wal", "-shm", "-journal")


@dataclass(frozen=True)
class BackupInfo:
    path: str
    created_at: str
    size_bytes: int
    schema_version: int
    jobs: int
    results: int
    events: int


def last_backup_marker(database: Path) -> Path:
    """Where ``backup_database`` records its last success (read by the status endpoint)."""
    return database.with_name(database.name + ".last-backup.json")


def restrict_permissions(path: Path, mode: int = 0o600) -> None:
    """Owner-only access on POSIX (no-op on Windows, where ACLs apply instead)."""
    if os.name == "posix" and path.exists():
        path.chmod(mode)


def secure_database_files(database: Path) -> list[str]:
    """Give the database and its sidecar files owner-only permissions. Returns warnings for
    files that could not be fixed (e.g. owned by another user)."""
    warnings: list[str] = []
    if os.name != "posix":
        return warnings
    for path in (database, *(Path(f"{database}{s}") for s in SIDECARS)):
        if not path.exists():
            continue
        if stat.S_IMODE(path.stat().st_mode) & 0o077:
            try:
                path.chmod(0o600)
            except OSError:
                warnings.append(f"{path.name} is readable by other users and could not be fixed")
    return warnings


def _connect_readonly(path: Path) -> sqlite3.Connection:
    if not path.is_file():
        raise StorageError(f"no database at {path}")
    conn = sqlite3.connect(path, isolation_level=None)
    conn.execute("PRAGMA query_only = ON")
    return conn


def check_database(path: Path, *, full: bool = True) -> list[str]:
    """Problems found by ``PRAGMA integrity_check`` (or ``quick_check``) and
    ``foreign_key_check``; an empty list means the file is sound."""
    try:
        with closing(_connect_readonly(path)) as conn:
            pragma = "integrity_check" if full else "quick_check"
            problems = [str(r[0]) for r in conn.execute(f"PRAGMA {pragma}") if str(r[0]) != "ok"]
            problems += [
                f"foreign key violation in {r[0]} (row {r[1]})"
                for r in conn.execute("PRAGMA foreign_key_check")
            ]
            return problems
    except sqlite3.DatabaseError as e:
        return [f"not a usable SQLite database: {type(e).__name__}"]


def _summary(conn: sqlite3.Connection, path: Path) -> BackupInfo:
    def count(table: str) -> int:
        try:
            return int(conn.execute(f"SELECT count(*) FROM {table}").fetchone()[0])
        except sqlite3.OperationalError:  # an empty, never-migrated database
            return 0

    return BackupInfo(
        path=str(path),
        created_at=datetime.now(UTC).isoformat(timespec="seconds"),
        size_bytes=path.stat().st_size if path.exists() else 0,
        schema_version=int(conn.execute("PRAGMA user_version").fetchone()[0]),
        jobs=count("jobs"),
        results=count("results"),
        events=count("job_events"),
    )


def _discard(path: Path) -> None:
    """Best-effort cleanup: on Linux, unlinking a path under a regular file raises
    NotADirectoryError rather than FileNotFoundError. The real operation reports real errors."""
    with suppress(OSError):
        path.unlink(missing_ok=True)


def _copy(source: Path, dest: Path) -> BackupInfo:
    """Snapshot ``source`` into ``dest`` (which must not exist), then verify it."""
    partial = dest.with_name(dest.name + ".partial")
    _discard(partial)
    dest.parent.mkdir(parents=True, exist_ok=True)
    try:
        with closing(_connect_readonly(source)) as src, closing(sqlite3.connect(partial)) as dst:
            src.backup(dst)  # consistent snapshot, committed WAL content included
            dst.execute("PRAGMA journal_mode = DELETE")  # a self-contained single file
        problems = check_database(partial)
        if problems:
            raise DatabaseCorruptError(f"the copy failed its integrity check: {problems[0]}")
        restrict_permissions(partial)
        partial.replace(dest)
    except BaseException:
        _discard(partial)
        raise
    with closing(_connect_readonly(dest)) as conn:
        return _summary(conn, dest)


def backup_database(source: Path, dest: Path) -> BackupInfo:
    """Online backup of ``source`` to the new file ``dest``; records it in the marker file."""
    if source.resolve() == dest.resolve():
        raise StorageError("the backup must be a different file")
    if dest.exists():
        raise StorageError(f"{dest} already exists")
    try:
        info = _copy(source, dest)
    except sqlite3.Error as e:
        raise StorageError(f"backup failed: {type(e).__name__}") from e
    except OSError as e:
        raise StorageError(f"cannot write the backup: {e.strerror or type(e).__name__}") from e
    marker = last_backup_marker(source)
    with suppress(OSError):  # the backup itself succeeded; the marker is informational
        marker.write_text(json.dumps(asdict(info)), encoding="utf-8")
        restrict_permissions(marker)
    return info


def read_last_backup(database: Path) -> BackupInfo | None:
    try:
        data = json.loads(last_backup_marker(database).read_text(encoding="utf-8"))
        return BackupInfo(**data)
    except (OSError, ValueError, TypeError):
        return None


def restore_database(backup: Path, target: Path, *, force: bool = False) -> BackupInfo:
    """Restore ``backup`` to ``target``. The backup is verified first; an existing target is
    only replaced with ``force`` (stop the API that uses it first)."""
    problems = check_database(backup)
    if problems:
        raise DatabaseCorruptError(f"{backup.name} failed its integrity check: {problems[0]}")
    with closing(_connect_readonly(backup)) as conn:
        version = int(conn.execute("PRAGMA user_version").fetchone()[0])
    if version > LATEST_VERSION:
        raise SchemaVersionError(f"backup schema v{version} is newer than this program")
    if target.exists() and not force:
        raise StorageError(f"{target} exists; stop the API and pass --force to replace it")
    staged = target.with_name(target.name + ".restoring")
    _discard(staged)
    try:
        _copy(backup, staged)
        for suffix in SIDECARS:  # stale WAL/SHM from the replaced file must not be replayed
            Path(f"{target}{suffix}").unlink(missing_ok=True)
        staged.replace(target)
    except sqlite3.Error as e:
        raise StorageError(f"restore failed: {type(e).__name__}") from e
    except OSError as e:
        raise StorageError(f"cannot write the restore: {e.strerror or type(e).__name__}") from e
    finally:
        _discard(staged)
    with closing(_connect_readonly(target)) as conn:
        return _summary(conn, target)
