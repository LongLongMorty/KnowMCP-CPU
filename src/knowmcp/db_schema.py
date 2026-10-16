"""Atomic, ordered migrations. Callbacks must not use executescript()."""

from __future__ import annotations

import sqlite3
from collections.abc import Callable, Sequence


class SchemaVersionError(RuntimeError):
    """Database version is newer than this application supports."""


def migrate(
    connection: sqlite3.Connection, kind: str, steps: Sequence[Callable[[sqlite3.Connection], None]]
) -> None:
    if connection.in_transaction:
        raise RuntimeError("Migration requires an idle connection")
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
