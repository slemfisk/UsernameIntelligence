"""SQLite access through ``aiosqlite`` (every statement runs on the connection's own thread,
never on the event loop).

Exactly two connections, both configured by ``_configure``:
- the *writer* (WAL, ``synchronous=NORMAL``, foreign keys, busy timeout). Write transactions
  are serialized by an asyncio lock and use explicit ``BEGIN IMMEDIATE``/``COMMIT``/``ROLLBACK``;
- the *reader* (``query_only``), so reads never see another coroutine's uncommitted writes.
"""

import asyncio
import logging
import sqlite3
from collections.abc import AsyncIterator, Sequence
from contextlib import asynccontextmanager, suppress
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import aiosqlite

from username_intel.storage.backup import backup_database, secure_database_files
from username_intel.storage.errors import DatabaseCorruptError, SchemaVersionError, StorageError
from username_intel.storage.migrations import LATEST_VERSION, apply_migrations, read_version

log = logging.getLogger("username_intel.storage")

MIN_SQLITE = (3, 38, 0)  # STRICT tables, built-in JSON functions
DEFAULT_DATABASE_PATH = Path("var/username-intel.db")
DATABASE_ENV = "USERNAME_INTEL_DATABASE"
Params = Sequence[Any]


def is_corruption(exc: sqlite3.Error) -> bool:
    return type(exc) is sqlite3.DatabaseError or "malformed" in str(exc)


async def _configure(conn: aiosqlite.Connection, *, busy_timeout_ms: int, writer: bool) -> None:
    conn.row_factory = sqlite3.Row
    # PRAGMA values can't be bound parameters; int() keeps these from being anything but numbers
    await conn.execute(f"PRAGMA busy_timeout = {int(busy_timeout_ms)}")
    await conn.execute("PRAGMA foreign_keys = ON")
    if writer:
        rows = list(await conn.execute_fetchall("PRAGMA journal_mode = WAL"))
        if str(rows[0][0]).lower() != "wal":
            raise StorageError("could not enable WAL journal mode")
        await conn.execute("PRAGMA synchronous = NORMAL")
    else:
        await conn.execute("PRAGMA query_only = ON")
    rows = list(await conn.execute_fetchall("PRAGMA foreign_keys"))
    if int(rows[0][0]) != 1:
        raise StorageError("could not enable foreign key enforcement")


class Database:
    def __init__(
        self, path: Path, writer: aiosqlite.Connection, reader: aiosqlite.Connection
    ) -> None:
        self.path = path
        self._writer = writer
        self._reader = reader
        self._write_lock = asyncio.Lock()
        self._read_lock = asyncio.Lock()
        self._closed = False

    @classmethod
    async def open(
        cls, path: str | Path, *, busy_timeout_ms: int = 5000, migrate: bool = True
    ) -> "Database":
        """Open (creating if needed), integrity-check and migrate. Raises DatabaseCorruptError,
        SchemaVersionError or StorageError; never returns a half-configured database."""
        if sqlite3.sqlite_version_info < MIN_SQLITE:
            raise StorageError(f"SQLite {sqlite3.sqlite_version} is too old (need 3.38+)")
        path = Path(path)
        if not await asyncio.to_thread(path.parent.exists):
            await asyncio.to_thread(path.parent.mkdir, mode=0o700, parents=True)
        writer: aiosqlite.Connection | None = None
        reader: aiosqlite.Connection | None = None
        try:
            writer = await aiosqlite.connect(path, isolation_level=None)
            await _configure(writer, busy_timeout_ms=busy_timeout_ms, writer=True)
            check = list(await writer.execute_fetchall("PRAGMA quick_check"))
            if not check or str(check[0][0]) != "ok":
                raise DatabaseCorruptError(f"{path.name} failed its integrity check")
            version = await read_version(writer)
            if version > LATEST_VERSION:
                raise SchemaVersionError(
                    f"database schema v{version} is newer than this program (v{LATEST_VERSION})"
                )
            if version < LATEST_VERSION:
                if not migrate:
                    raise SchemaVersionError(
                        f"database schema v{version} needs migration to v{LATEST_VERSION}"
                    )
                if version > 0:  # existing data: keep a verified copy before changing it
                    stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
                    dest = path.with_name(f"{path.name}.pre-v{LATEST_VERSION}-{stamp}.bak")
                    await asyncio.to_thread(backup_database, path, dest)
                    log.warning("backed up %s to %s before migrating", path.name, dest.name)
                await apply_migrations(writer)
            for warning in await asyncio.to_thread(secure_database_files, path):
                log.warning("database permissions: %s", warning)
            reader = await aiosqlite.connect(path, isolation_level=None)
            await _configure(reader, busy_timeout_ms=busy_timeout_ms, writer=False)
        except sqlite3.Error as e:
            await _close_all(writer, reader)
            if is_corruption(e):
                raise DatabaseCorruptError(f"{path.name} is not a usable SQLite database") from e
            raise StorageError(f"could not open the database: {type(e).__name__}") from e
        except BaseException:
            await _close_all(writer, reader)
            raise
        return cls(path, writer, reader)

    def _check_open(self) -> None:
        if self._closed:
            raise StorageError("database is closed")

    @asynccontextmanager
    async def transaction(self) -> AsyncIterator[aiosqlite.Connection]:
        """Serialized write transaction: COMMIT on success, ROLLBACK on any exception
        (including cancellation)."""
        async with self._write_lock:
            self._check_open()
            await self._writer.execute("BEGIN IMMEDIATE")
            try:
                yield self._writer
            except BaseException:
                # ponytail: a second cancellation during ROLLBACK could leave it unfinished;
                # the next BEGIN would then fail loudly rather than mix transactions
                with suppress(sqlite3.Error):
                    await self._writer.execute("ROLLBACK")
                raise
            try:
                await self._writer.execute("COMMIT")
            except BaseException:
                with suppress(sqlite3.Error):
                    await self._writer.execute("ROLLBACK")
                raise

    async def fetchall(self, sql: str, params: Params = ()) -> list[sqlite3.Row]:
        """Read committed data (reader connection)."""
        async with self._read_lock:
            self._check_open()
            return list(await self._reader.execute_fetchall(sql, params))

    @asynccontextmanager
    async def snapshot(self) -> AsyncIterator[aiosqlite.Connection]:
        """Several reads that must agree (e.g. a page and its total): one read transaction, so
        every statement sees the same committed state even while writers commit in between.
        Single reads take the same lock, so a snapshot never makes another read stale."""
        async with self._read_lock:
            self._check_open()
            await self._reader.execute("BEGIN")
            try:
                yield self._reader
            finally:
                with suppress(sqlite3.Error):
                    await self._reader.execute("COMMIT")

    async def fetchone(self, sql: str, params: Params = ()) -> sqlite3.Row | None:
        rows = await self.fetchall(sql, params)
        return rows[0] if rows else None

    async def vacuum(self) -> None:
        """Rebuild the file to return free pages to the OS (outside any transaction)."""
        async with self._write_lock:
            self._check_open()
            await self._writer.execute("VACUUM")

    async def close(self) -> None:
        if not self._closed:
            self._closed = True
            async with self._write_lock, self._read_lock:  # let in-flight work finish
                await _close_all(self._writer, self._reader)

    @property
    def closed(self) -> bool:
        return self._closed


async def peek_schema_version(path: str | Path) -> int | None:
    """Schema version of an existing database file without migrating it (None if absent)."""
    path = Path(path)
    if not await asyncio.to_thread(path.exists):
        return None
    try:
        async with aiosqlite.connect(path) as conn:
            return await read_version(conn)
    except sqlite3.Error as e:
        raise DatabaseCorruptError(f"{path.name} is not a usable SQLite database") from e


async def _close_all(*conns: aiosqlite.Connection | None) -> None:
    for conn in conns:
        if conn is not None:
            with suppress(Exception):
                await conn.close()
