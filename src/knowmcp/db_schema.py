"""Atomic, ordered migrations. Callbacks must not use executescript()."""

from __future__ import annotations

import shutil
import sqlite3
from collections.abc import Callable, Sequence
from pathlib import Path

from .logging import get_logger

logger = get_logger(__name__)


class SchemaVersionError(RuntimeError):
    """Database version is newer than this application supports."""


def migrate(
    connection: sqlite3.Connection,
    kind: str,
    steps: Sequence[Callable[[sqlite3.Connection], None]],
    *,
    backup_path: Path | str | None = None,
) -> None:
    if connection.in_transaction:
        raise RuntimeError("Migration requires an idle connection")
    # A file database that is about to be upgraded is first copied to
    # "<name>.bak": the transaction keeps a failed migration from committing,
    # but only a backup can rescue data from a migration that is *logically*
    # wrong. Brand-new (empty) databases are not backed up.
    if connection.execute("PRAGMA user_version").fetchone()[0] < len(steps):
        _backup_before_migration(connection, backup_path)
    connection.execute("BEGIN IMMEDIATE")
    try:
        version = connection.execute("PRAGMA user_version").fetchone()[0]
        if version > len(steps):
            raise SchemaVersionError(
                f"{kind} schema version {version} is newer than supported {len(steps)}; "
                "upgrade KnowMCP or restore a compatible backup"
            )
        for index in range(version, len(steps)):
            steps[index](connection)
            connection.execute(f"PRAGMA user_version = {index + 1}")
        connection.commit()
    except BaseException:
        connection.rollback()
        raise
    if version < len(steps):
        logger.info(
            "%s schema migrated v%d -> v%d (%d step(s))",
            kind, version, len(steps), len(steps) - version,
        )


def _backup_before_migration(
    connection: sqlite3.Connection, backup_path: Path | str | None
) -> None:
    """Best-effort copy of an existing database before it is migrated."""
    if backup_path is None:
        return
    path = Path(backup_path)
    if not path.is_file():
        return
    if connection.execute("SELECT 1 FROM sqlite_master LIMIT 1").fetchone() is None:
        return  # brand-new database: no data to protect
    try:
        # Fold the WAL into the main file so the copy is a complete database.
        connection.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    except sqlite3.OperationalError:
        pass
    target = path.with_name(path.name + ".bak")
    try:
        shutil.copy2(path, target)
        logger.info("Backed up %s -> %s before migration", path, target)
    except OSError:
        logger.warning("Could not back up %s before migration", path, exc_info=True)


def _sql(script: str) -> Callable[[sqlite3.Connection], None]:
    # Static DDL only: no triggers or semicolons within literals.
    def apply(connection: sqlite3.Connection) -> None:
        for statement in script.split(";"):
            if statement.strip():
                connection.execute(statement)

    return apply


def _vector_times(connection: sqlite3.Connection) -> None:
    columns = {row[1] for row in connection.execute("PRAGMA table_info(chunks)")}
    for column in ("modified_at", "indexed_at"):
        if column not in columns:
            connection.execute(f"ALTER TABLE chunks ADD COLUMN {column} REAL")


def _evidence_ledger_table(connection: sqlite3.Connection) -> None:
    connection.execute(
        """
        CREATE TABLE IF NOT EXISTS evidence_ledger (
            scope       TEXT NOT NULL,
            chunk_id    TEXT NOT NULL,
            retrieved_at REAL NOT NULL,
            PRIMARY KEY (scope, chunk_id)
        )
        """
    )
    connection.execute(
        "CREATE INDEX IF NOT EXISTS ix_evidence_ledger_scope "
        "ON evidence_ledger(scope, retrieved_at)"
    )


def _answer_audit_support(connection: sqlite3.Connection) -> None:
    """Add the claim-support JSON column to an existing audit table."""
    columns = {
        row[1] for row in connection.execute("PRAGMA table_info(answer_audits)")
    }
    if "support" not in columns:
        connection.execute("ALTER TABLE answer_audits ADD COLUMN support TEXT")


def _facts_table_contract(connection: sqlite3.Connection) -> None:
    """Add table-contract columns to an existing facts table (additive)."""
    columns = {row[1] for row in connection.execute("PRAGMA table_info(facts)")}
    for column in ("table_id", "table_source", "sheet", "table_quality"):
        if column not in columns:
            connection.execute(f"ALTER TABLE facts ADD COLUMN {column} TEXT")
    connection.execute(
        "CREATE INDEX IF NOT EXISTS ix_facts_table ON facts (collection, table_id)"
    )


INDEX_MIGRATIONS = (
    _sql("""
                CREATE TABLE IF NOT EXISTS manifest (
                    collection   TEXT NOT NULL,
                    source_path  TEXT NOT NULL,
                    file_hash    TEXT NOT NULL,
                    chunk_count  INTEGER NOT NULL DEFAULT 0,
                    content_type TEXT NOT NULL,
                    mtime        REAL NOT NULL DEFAULT 0,
                    size         INTEGER NOT NULL DEFAULT 0,
                    indexed_at   REAL NOT NULL,
                    PRIMARY KEY (collection, source_path)
                )
                ;
                CREATE TABLE IF NOT EXISTS sync_sources (
                    collection     TEXT NOT NULL,
                    path           TEXT NOT NULL,
                    include        TEXT,
                    exclude        TEXT,
                    content_types  TEXT,
                    created_at     REAL NOT NULL,
                    last_sync_at   REAL,
                    last_status    TEXT,
                    last_error     TEXT,
                    last_indexed   INTEGER,
                    last_removed   INTEGER,
                    last_errors    INTEGER,
                    last_elapsed   REAL,
                    PRIMARY KEY (collection, path)
                )
                """),
    _sql(
        """CREATE TABLE IF NOT EXISTS collection_info (name TEXT PRIMARY KEY, description TEXT NOT NULL)"""
    ),
    _sql("""
        CREATE TABLE index_recovery (
            id TEXT PRIMARY KEY,
            collection TEXT NOT NULL,
            path TEXT NOT NULL,
            base_path TEXT,
            is_directory INTEGER NOT NULL,
            include_patterns TEXT,
            exclude_patterns TEXT,
            content_types TEXT,
            force INTEGER NOT NULL,
            keep_synced INTEGER,
            status TEXT NOT NULL,
            error TEXT,
            created_at REAL NOT NULL
        );
        CREATE INDEX ix_index_recovery_collection ON index_recovery(collection)
    """),
    _sql("""CREATE TABLE IF NOT EXISTS reports (
        collection TEXT NOT NULL, report_id TEXT NOT NULL, source_path TEXT NOT NULL,
        file_hash TEXT NOT NULL, inferred TEXT NOT NULL, overrides TEXT NOT NULL DEFAULT '{}',
        updated_at REAL NOT NULL, PRIMARY KEY (collection, report_id),
        UNIQUE (collection, source_path)
    )"""),
    _sql("""
CREATE TABLE IF NOT EXISTS answer_audits (
    id TEXT PRIMARY KEY,
    collection TEXT NOT NULL,
    question TEXT NOT NULL,
    answer TEXT NOT NULL,
    citations TEXT NOT NULL,
    status TEXT NOT NULL,
    created_at REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS ix_answer_audits_collection ON answer_audits(collection, created_at)
"""),
    _answer_audit_support,
    _evidence_ledger_table,
)
VECTOR_MIGRATIONS = (
    _sql("""
CREATE TABLE IF NOT EXISTS collections (
    name       TEXT PRIMARY KEY,
    dim        INTEGER NOT NULL,
    sparse     INTEGER NOT NULL DEFAULT 0,
    created_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS chunks (
    rowid         INTEGER PRIMARY KEY,
    id            TEXT NOT NULL,
    collection    TEXT NOT NULL,
    source_path   TEXT NOT NULL,
    relative_path TEXT NOT NULL,
    content_type  TEXT NOT NULL,
    chunk_index   INTEGER NOT NULL,
    file_hash     TEXT NOT NULL,
    text          TEXT NOT NULL,
    metadata      TEXT NOT NULL,
    dense         BLOB NOT NULL,
    sparse        TEXT,
    UNIQUE (collection, id)
);
CREATE INDEX IF NOT EXISTS ix_chunks_source ON chunks (collection, source_path);
CREATE INDEX IF NOT EXISTS ix_chunks_type ON chunks (collection, content_type);
"""),
    _vector_times,
    _sql("""
CREATE TABLE IF NOT EXISTS facts (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    collection TEXT NOT NULL,
    source_path TEXT NOT NULL,
    file_hash TEXT NOT NULL,
    chunk_id TEXT,
    page INTEGER,
    table_index INTEGER,
    row_index INTEGER,
    row_label TEXT,
    col_index INTEGER,
    col_label TEXT,
    value_text TEXT NOT NULL,
    value_num REAL,
    unit TEXT,
    table_quality TEXT,
    indexed_at REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS ix_facts_source ON facts (collection, source_path, page);
CREATE INDEX IF NOT EXISTS ix_facts_chunk ON facts (collection, chunk_id);
"""),
    _facts_table_contract,
)
EMBEDDING_MIGRATIONS = (
    _sql(
        """CREATE TABLE IF NOT EXISTS embedding_cache (text_hash TEXT NOT NULL, fingerprint TEXT NOT NULL, dim INTEGER NOT NULL, dense BLOB NOT NULL, sparse_index BLOB, sparse_value BLOB, created_at REAL NOT NULL, PRIMARY KEY (text_hash, fingerprint))"""
    ),
)
OCR_MIGRATIONS = (
    _sql(
        """CREATE TABLE IF NOT EXISTS ocr_cache (hash TEXT PRIMARY KEY, text TEXT NOT NULL, created_at REAL NOT NULL)"""
    ),
)
