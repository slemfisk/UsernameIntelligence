"""Ordered schema migrations.

The schema version is ``PRAGMA user_version``; ``schema_migrations`` records when each step was
applied. Each migration runs in its own transaction (SQLite DDL is transactional), so a failed
step leaves the previous version intact. Never edit a released migration: add a new one.
"""

from dataclasses import dataclass
from datetime import UTC, datetime

import aiosqlite

STATES = "'pending','running','completed','cancelled','failed','interrupted'"
VERDICTS = "'found','not_found','unknown','blocked','error'"
EVENT_TYPES = (
    "'job_started','progress','job_completed','job_failed','job_cancelled','job_interrupted'"
)


@dataclass(frozen=True)
class Migration:
    version: int
    description: str
    statements: tuple[str, ...]


MIGRATIONS: tuple[Migration, ...] = (
    Migration(
        1,
        "jobs, results, skipped checks, events and dataset versions",
        (
            """CREATE TABLE schema_migrations (
                version INTEGER PRIMARY KEY,
                description TEXT NOT NULL,
                applied_at TEXT NOT NULL
            ) STRICT""",
            """CREATE TABLE dataset_versions (
                dataset_sha256 TEXT PRIMARY KEY CHECK (length(dataset_sha256) = 64),
                dataset_version TEXT NOT NULL CHECK (length(dataset_version) BETWEEN 1 AND 64),
                imported_at TEXT NOT NULL,
                metadata_json TEXT NOT NULL
                    CHECK (json_valid(metadata_json) AND length(metadata_json) <= 65536)
            ) STRICT""",
            f"""CREATE TABLE jobs (
                job_id TEXT PRIMARY KEY CHECK (length(job_id) = 32),
                owner_id TEXT NOT NULL CHECK (length(owner_id) BETWEEN 1 AND 64),
                state TEXT NOT NULL CHECK (state IN ({STATES})),
                created_at TEXT NOT NULL,
                started_at TEXT,
                finished_at TEXT,
                updated_at TEXT NOT NULL,
                dataset_sha256 TEXT NOT NULL REFERENCES dataset_versions (dataset_sha256),
                dataset_version TEXT NOT NULL,
                configuration_json TEXT NOT NULL
                    CHECK (json_valid(configuration_json) AND length(configuration_json) <= 16384),
                total INTEGER NOT NULL CHECK (total >= 0),
                result_count INTEGER NOT NULL DEFAULT 0 CHECK (result_count >= 0),
                skipped_count INTEGER NOT NULL DEFAULT 0 CHECK (skipped_count >= 0),
                error_count INTEGER NOT NULL DEFAULT 0 CHECK (error_count >= 0),
                counts_json TEXT NOT NULL DEFAULT '{{}}' CHECK (json_valid(counts_json)),
                cancel_requested INTEGER NOT NULL DEFAULT 0 CHECK (cancel_requested IN (0, 1)),
                failure TEXT CHECK (failure IS NULL OR length(failure) <= 200),
                last_event_id INTEGER NOT NULL DEFAULT 0 CHECK (last_event_id >= 0),
                schema_version INTEGER NOT NULL,
                CHECK (finished_at IS NULL OR state NOT IN ('pending', 'running'))
            ) STRICT""",
            "CREATE INDEX jobs_owner_created ON jobs (owner_id, created_at DESC, job_id)",
            "CREATE INDEX jobs_state_finished ON jobs (state, finished_at)",
            f"""CREATE TABLE results (
                id INTEGER PRIMARY KEY,
                job_id TEXT NOT NULL REFERENCES jobs (job_id) ON DELETE CASCADE,
                seq INTEGER NOT NULL CHECK (seq >= 0),
                username TEXT NOT NULL CHECK (length(username) BETWEEN 1 AND 200),
                site_id TEXT NOT NULL CHECK (length(site_id) BETWEEN 1 AND 128),
                site_name TEXT NOT NULL CHECK (length(site_name) BETWEEN 1 AND 500),
                category TEXT NOT NULL,
                verdict TEXT NOT NULL CHECK (verdict IN ({VERDICTS})),
                confidence REAL NOT NULL CHECK (confidence BETWEEN 0 AND 1),
                confidence_level TEXT NOT NULL,
                reason TEXT NOT NULL CHECK (length(reason) <= 1000),
                evidence_json TEXT NOT NULL
                    CHECK (json_valid(evidence_json) AND length(evidence_json) <= 32768),
                http_status INTEGER CHECK (http_status IS NULL OR http_status BETWEEN 100 AND 599),
                url TEXT CHECK (url IS NULL OR length(url) <= 2048),
                attempts INTEGER NOT NULL CHECK (attempts >= 0),
                error_kind TEXT,
                started_at TEXT NOT NULL,
                checked_at TEXT NOT NULL,
                UNIQUE (job_id, seq),
                UNIQUE (job_id, username, site_id)
            ) STRICT""",
            "CREATE INDEX results_job_verdict ON results (job_id, verdict, seq)",
            """CREATE TABLE skipped_checks (
                id INTEGER PRIMARY KEY,
                job_id TEXT NOT NULL REFERENCES jobs (job_id) ON DELETE CASCADE,
                seq INTEGER NOT NULL CHECK (seq >= 0),
                username TEXT NOT NULL CHECK (length(username) BETWEEN 1 AND 200),
                site_id TEXT NOT NULL CHECK (length(site_id) BETWEEN 1 AND 128),
                site_name TEXT NOT NULL CHECK (length(site_name) BETWEEN 1 AND 500),
                category TEXT NOT NULL,
                reason TEXT NOT NULL CHECK (length(reason) <= 1000),
                created_at TEXT NOT NULL,
                UNIQUE (job_id, seq),
                UNIQUE (job_id, username, site_id)
            ) STRICT""",
            f"""CREATE TABLE job_events (
                job_id TEXT NOT NULL REFERENCES jobs (job_id) ON DELETE CASCADE,
                event_id INTEGER NOT NULL CHECK (event_id > 0),
                event_type TEXT NOT NULL CHECK (event_type IN ({EVENT_TYPES})),
                timestamp TEXT NOT NULL,
                payload_json TEXT NOT NULL
                    CHECK (json_valid(payload_json) AND length(payload_json) <= 16384),
                PRIMARY KEY (job_id, event_id)
            ) STRICT, WITHOUT ROWID""",
        ),
    ),
    Migration(
        2,
        "stable site identities across dataset versions",
        (
            """CREATE TABLE site_identities (
                site_id TEXT PRIMARY KEY CHECK (length(site_id) BETWEEN 1 AND 128),
                current_name TEXT NOT NULL CHECK (length(current_name) BETWEEN 1 AND 500),
                uri_fingerprint TEXT NOT NULL CHECK (length(uri_fingerprint) = 16),
                explicit_id INTEGER NOT NULL CHECK (explicit_id IN (0, 1)),
                first_seen_sha256 TEXT NOT NULL REFERENCES dataset_versions (dataset_sha256),
                last_seen_sha256 TEXT NOT NULL REFERENCES dataset_versions (dataset_sha256),
                first_seen_at TEXT NOT NULL,
                last_seen_at TEXT NOT NULL
            ) STRICT""",
            "CREATE INDEX site_identities_fingerprint ON site_identities (uri_fingerprint)",
        ),
    ),
    Migration(
        3,
        "structured explanation per result (rule, decisive and conflicting signals)",
        (
            """ALTER TABLE results ADD COLUMN explanation_json TEXT
                CHECK (explanation_json IS NULL
                       OR (json_valid(explanation_json) AND length(explanation_json) <= 4096))""",
        ),
    ),
)
LATEST_VERSION = MIGRATIONS[-1].version


async def read_version(conn: aiosqlite.Connection) -> int:
    rows = list(await conn.execute_fetchall("PRAGMA user_version"))
    return int(rows[0][0])


async def apply_migrations(conn: aiosqlite.Connection, target: int = LATEST_VERSION) -> list[int]:
    """Apply pending migrations up to ``target``; returns the versions applied."""
    applied: list[int] = []
    current = await read_version(conn)
    for migration in MIGRATIONS:
        if not current < migration.version <= target:
            continue
        await conn.execute("BEGIN IMMEDIATE")
        try:
            for statement in migration.statements:
                await conn.execute(statement)
            await conn.execute(
                "INSERT INTO schema_migrations (version, description, applied_at) VALUES (?, ?, ?)",
                (migration.version, migration.description, datetime.now(UTC).isoformat()),
            )
            # PRAGMA values can't be bound parameters; this is an int from code, not input
            await conn.execute(f"PRAGMA user_version = {int(migration.version)}")
            await conn.execute("COMMIT")
        except BaseException:
            await conn.execute("ROLLBACK")
            raise
        applied.append(migration.version)
    return applied
