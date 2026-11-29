"""Storage exceptions. Messages never contain row contents (usernames, evidence)."""


class StorageError(Exception):
    """Any persistence failure. API layers map it to a generic error."""


class DatabaseCorruptError(StorageError):
    """The file is not a usable SQLite database or failed its integrity check."""


class SchemaVersionError(StorageError):
    """The schema is newer than this program, or needs a migration that was not allowed."""


class DiskFullError(StorageError):
    """SQLITE_FULL: the disk (or the database's page limit) is full. Nothing was written."""


class DatabaseBusyError(StorageError):
    """SQLITE_BUSY/LOCKED after the busy timeout: another process holds the write lock."""


class CorruptRecordError(StorageError):
    """A stored row could not be parsed back into its model (tampering or a bug)."""


class RecordTooLargeError(StorageError):
    """A JSON field exceeded its size limit and was not written."""


class JobNotActiveError(StorageError):
    """A write targeted a job that is missing or already terminal."""
