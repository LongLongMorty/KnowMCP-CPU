from __future__ import annotations

import sqlite3
import threading
import time
from collections.abc import Iterator
from pathlib import Path

from ..models import ContentType


class IndexState:
    """SQLite-backed manifest used to decide what needs (re)indexing."""

    def __init__(self, db_path: Path, wal_mode: bool = True) -> None:
        """Initialize manifest database.

        Args:
            db_path: Path to SQLite database file.
            wal_mode: Enable Write-Ahead Logging for better concurrency (default True).
        """
        self._path = db_path
        self._path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()
        self._connection = sqlite3.connect(str(db_path), check_same_thread=False)
        self._connection.row_factory = sqlite3.Row

        # WAL mode: readers don't block writers, better for concurrent access.
        if wal_mode:
            self._connection.execute("PRAGMA journal_mode=WAL")

        # Allow up to 5 seconds for lock acquisition.
        self._connection.execute("PRAGMA busy_timeout=5000")

        self._initialize()

    def _initialize(self) -> None:
        with self._lock:
            self._connection.execute(
                """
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
                """
            )
            self._connection.commit()

    def get_hash(self, collection: str, source_path: str) -> str | None:
        with self._lock:
            row = self._connection.execute(
                "SELECT file_hash FROM manifest WHERE collection = ? AND source_path = ?",
                (collection, source_path),
            ).fetchone()
        return row["file_hash"] if row else None

    def is_unchanged(self, collection: str, source_path: str, file_hash: str) -> bool:
        return self.get_hash(collection, source_path) == file_hash

    def is_unchanged_by_stat(
        self, collection: str, source_path: str, size: int, mtime: float
    ) -> bool:
        """Fast change check using the stored ``(size, mtime)`` — no file read.

        Used to skip hashing files whose stat is identical to the last index
        (avoids re-reading every byte on a no-op re-scan).
        """
        with self._lock:
            row = self._connection.execute(
                "SELECT size, mtime FROM manifest "
                "WHERE collection = ? AND source_path = ?",
                (collection, source_path),
            ).fetchone()
        if row is None:
            return False
        return int(row["size"]) == int(size) and float(row["mtime"]) == float(mtime)

    def update_stat(
        self, collection: str, source_path: str, size: int, mtime: float
    ) -> None:
        """Refresh the stored stat after a content-stable touch (mtime change)."""
        with self._lock:
            self._connection.execute(
                "UPDATE manifest SET size = ?, mtime = ? "
                "WHERE collection = ? AND source_path = ?",
                (int(size), float(mtime), collection, source_path),
            )
            self._connection.commit()

    def find_hash_owner(
        self, collection: str, file_hash: str, exclude_source: str
    ) -> str | None:
        """Return a source with this content hash (other than *exclude_source*)."""
        with self._lock:
            row = self._connection.execute(
                "SELECT source_path FROM manifest "
                "WHERE collection = ? AND file_hash = ? AND source_path <> ? LIMIT 1",
                (collection, file_hash, exclude_source),
            ).fetchone()
        return row["source_path"] if row else None

    def record(
        self,
        collection: str,
        source_path: str,
        file_hash: str,
        *,
        chunk_count: int,
        content_type: ContentType,
        mtime: float,
        size: int,
    ) -> None:
        with self._lock:
            self._connection.execute(
                """
                INSERT INTO manifest
                    (collection, source_path, file_hash, chunk_count,
                     content_type, mtime, size, indexed_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(collection, source_path) DO UPDATE SET
                    file_hash = excluded.file_hash,
                    chunk_count = excluded.chunk_count,
                    content_type = excluded.content_type,
                    mtime = excluded.mtime,
                    size = excluded.size,
                    indexed_at = excluded.indexed_at
                """,
                (
                    collection,
                    source_path,
                    file_hash,
                    chunk_count,
                    content_type.value,
                    mtime,
                    size,
                    time.time(),
                ),
            )
            self._connection.commit()

    def remove(self, collection: str, source_path: str) -> None:
        with self._lock:
            self._connection.execute(
                "DELETE FROM manifest WHERE collection = ? AND source_path = ?",
                (collection, source_path),
            )
            self._connection.commit()

    def sources(self, collection: str) -> Iterator[str]:
        with self._lock:
            rows = self._connection.execute(
                "SELECT source_path FROM manifest WHERE collection = ?",
                (collection,),
            ).fetchall()
        for row in rows:
            yield row["source_path"]

    def collections(self) -> list[str]:
        with self._lock:
            rows = self._connection.execute(
                "SELECT DISTINCT collection FROM manifest ORDER BY collection"
            ).fetchall()
        return [row["collection"] for row in rows]

    def stats(self, collection: str) -> dict:
        with self._lock:
            row = self._connection.execute(
                """
                SELECT COUNT(*) AS files, COALESCE(SUM(chunk_count), 0) AS chunks
                FROM manifest WHERE collection = ?
                """,
                (collection,),
            ).fetchone()
        return {"files": int(row["files"]), "chunks": int(row["chunks"])}

    def close(self) -> None:
        with self._lock:
            self._connection.close()
