from __future__ import annotations

import json
import sqlite3
import threading
import time
from collections.abc import Iterable, Iterator
from pathlib import Path

from ..db_schema import INDEX_MIGRATIONS, migrate
from ..models import ContentType


def _answer_audit_row(row: sqlite3.Row) -> dict:
    raw_support = row["support"] if "support" in row.keys() else None
    support = None
    claims: list[dict] = []
    feedback: list[dict] = []
    retry = None
    if raw_support:
        try:
            payload = json.loads(raw_support)
        except (TypeError, json.JSONDecodeError):
            payload = None
        if isinstance(payload, dict):
            support = payload.get("summary")
            claims = payload.get("claims") or []
            feedback = payload.get("feedback") or []
            retry = payload.get("retry")
    return {
        "id": row["id"],
        "collection": row["collection"],
        "question": row["question"],
        "answer": row["answer"],
        "citations": json.loads(row["citations"]),
        "status": row["status"],
        "support": support,
        "claims": claims,
        "feedback": feedback,
        "retry": retry,
        "created_at": row["created_at"],
    }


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
            try:
                migrate(self._connection, "index state", INDEX_MIGRATIONS, backup_path=self._path)
            except BaseException:
                self._connection.close()
                raise

    def collection_info(self, collection: str) -> dict:
        with self._lock:
            row = self._connection.execute(
                "SELECT description FROM collection_info WHERE name = ?", (collection,)
            ).fetchone()
            types = self._connection.execute(
                "SELECT DISTINCT content_type FROM manifest WHERE collection = ? ORDER BY content_type", (collection,)
            ).fetchall()
        return {"description": row[0] if row else "", "content_types": [r[0] for r in types]}

    def set_description(self, collection: str, description: str) -> None:
        if len(description) > 2000:
            raise ValueError("知识库描述不能超过 2000 字符")
        self.collection_info(collection)
        with self._lock, self._connection:
            self._connection.execute(
                "INSERT INTO collection_info VALUES (?, ?) ON CONFLICT(name) DO UPDATE SET description=excluded.description",
                (collection, description.strip()),
            )

    def delete_collection_info(self, collection: str) -> None:
        self.collection_info(collection)
        with self._lock, self._connection:
            self._connection.execute("DELETE FROM index_recovery WHERE collection = ?", (collection,))
            self._connection.execute("DELETE FROM collection_info WHERE name = ?", (collection,))

    def begin_recovery(
        self, operation_id: str, collection: str, path: str, *, is_directory: bool,
        include: list[str] | None, exclude: list[str] | None,
        content_types: list[str] | None, force: bool, keep_synced: bool | None,
        base_path: str | None = None,
    ) -> None:
        with self._lock, self._connection:
            self._connection.execute(
                "INSERT INTO index_recovery VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (operation_id, collection, path, base_path, int(is_directory),
                 json.dumps(include) if include is not None else None,
                 json.dumps(exclude) if exclude is not None else None,
                 json.dumps(content_types) if content_types is not None else None,
                 int(force), None if keep_synced is None else int(keep_synced),
                 "pending", None, time.time()),
            )

    def list_recoveries(self, collection: str | None = None) -> list[dict]:
        with self._lock:
            if collection is None:
                rows = self._connection.execute(
                    "SELECT * FROM index_recovery ORDER BY created_at, id"
                ).fetchall()
            else:
                rows = self._connection.execute(
                    "SELECT * FROM index_recovery WHERE collection = ? ORDER BY created_at, id",
                    (collection,),
                ).fetchall()
        result = []
        for row in rows:
            item = dict(row)
            item["include"] = json.loads(item.pop("include_patterns")) if row["include_patterns"] is not None else None
            item["exclude"] = json.loads(item.pop("exclude_patterns")) if row["exclude_patterns"] is not None else None
            item["content_types"] = json.loads(item["content_types"]) if item["content_types"] is not None else None
            item["is_directory"] = bool(item["is_directory"])
            item["force"] = bool(item["force"])
            if item["keep_synced"] is not None:
                item["keep_synced"] = bool(item["keep_synced"])
            result.append(item)
        return result

    def fail_recovery(self, operation_id: str, error: str) -> None:
        with self._lock, self._connection:
            self._connection.execute(
                "UPDATE index_recovery SET status = ?, error = ? WHERE id = ?",
                ("error", error[:500], operation_id),
            )

    def complete_recovery(self, operation_id: str) -> None:
        with self._lock, self._connection:
            self._connection.execute("DELETE FROM index_recovery WHERE id = ?", (operation_id,))

    def cancel_recoveries_for_source(self, collection: str, source: str) -> None:
        """Cancel pending operations which would reintroduce a deleted document."""
        source_path = Path(source)
        with self._lock, self._connection:
            rows = self._connection.execute(
                "SELECT id, path, is_directory FROM index_recovery WHERE collection = ?",
                (collection,),
            ).fetchall()
            ids = [
                (row["id"],) for row in rows
                if row["path"] == source
                or (row["is_directory"] and Path(row["path"]) in source_path.parents)
            ]
            self._connection.executemany("DELETE FROM index_recovery WHERE id = ?", ids)

    # ------------------------------------------------------------ sync sources

    def register_source(
        self,
        collection: str,
        path: str,
        *,
        include: list[str] | None = None,
        exclude: list[str] | None = None,
        content_types: list[str] | None = None,
    ) -> None:
        """Add or update a sync source; its last-sync status is preserved."""
        with self._lock:
            self._connection.execute(
                """
                INSERT INTO sync_sources (collection, path, include, exclude, content_types, created_at)
                VALUES (?, ?, ?, ?, ?, ?)
                ON CONFLICT(collection, path) DO UPDATE SET
                    include = excluded.include,
                    exclude = excluded.exclude,
                    content_types = excluded.content_types
                """,
                (
                    collection,
                    path,
                    json.dumps(include) if include else None,
                    json.dumps(exclude) if exclude else None,
                    json.dumps(content_types) if content_types else None,
                    time.time(),
                ),
            )
            self._connection.commit()

    def unregister_source(self, collection: str, path: str | None = None) -> int:
        """Remove one source, or every source of *collection* when path is None."""
        with self._lock:
            if path is None:
                cursor = self._connection.execute(
                    "DELETE FROM sync_sources WHERE collection = ?", (collection,)
                )
            else:
                cursor = self._connection.execute(
                    "DELETE FROM sync_sources WHERE collection = ? AND path = ?",
                    (collection, path),
                )
            self._connection.commit()
            return cursor.rowcount

    def list_sources(self, collection: str | None = None) -> list[dict]:
        with self._lock:
            if collection is None:
                rows = self._connection.execute(
                    "SELECT * FROM sync_sources ORDER BY collection, path"
                ).fetchall()
            else:
                rows = self._connection.execute(
                    "SELECT * FROM sync_sources WHERE collection = ? ORDER BY path",
                    (collection,),
                ).fetchall()
        sources = []
        for row in rows:
            item = dict(row)
            for key in ("include", "exclude", "content_types"):
                item[key] = json.loads(item[key]) if item[key] else None
            sources.append(item)
        return sources

    def record_sync(
        self,
        collection: str,
        path: str,
        *,
        status: str,
        error: str | None = None,
        indexed: int = 0,
        removed: int = 0,
        errors: int = 0,
        elapsed: float = 0.0,
    ) -> None:
        with self._lock:
            self._connection.execute(
                """
                UPDATE sync_sources SET last_sync_at = ?, last_status = ?, last_error = ?,
                    last_indexed = ?, last_removed = ?, last_errors = ?, last_elapsed = ?
                WHERE collection = ? AND path = ?
                """,
                (time.time(), status, error, indexed, removed, errors, round(elapsed, 3),
                 collection, path),
            )
            self._connection.commit()

    def times(self, collection: str) -> dict[str, tuple[float, float]]:
        """source_path -> (mtime, indexed_at) from the manifest."""
        with self._lock:
            rows = self._connection.execute(
                "SELECT source_path, mtime, indexed_at FROM manifest WHERE collection = ?",
                (collection,),
            ).fetchall()
        return {row["source_path"]: (float(row["mtime"]), float(row["indexed_at"])) for row in rows}

    def entries(self, collection: str) -> list[tuple[str, int]]:
        """(source_path, chunk_count) for every manifest row of *collection*."""
        with self._lock:
            rows = self._connection.execute(
                "SELECT source_path, chunk_count FROM manifest WHERE collection = ?",
                (collection,),
            ).fetchall()
        return [(row["source_path"], int(row["chunk_count"])) for row in rows]

    def entries_with_hash(self, collection: str) -> list[tuple[str, str, int]]:
        with self._lock:
            rows = self._connection.execute(
                "SELECT source_path, file_hash, chunk_count FROM manifest WHERE collection = ?",
                (collection,),
            ).fetchall()
        return [(row["source_path"], row["file_hash"], int(row["chunk_count"])) for row in rows]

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
            self._connection.execute(
                "DELETE FROM reports WHERE collection = ? AND source_path = ?",
                (collection, source_path),
            )
            self._connection.commit()

    def save_report(self, collection: str, report_id: str, source: str,
                    file_hash: str, inferred: dict | None) -> None:
        with self._lock, self._connection:
            if inferred is None:
                # A different parser/OCR setting may miss the same cover. Keep
                # reviewed metadata for unchanged content, never for a replacement.
                self._connection.execute("DELETE FROM reports WHERE collection=? AND source_path=? AND file_hash<>?",
                                         (collection, source, file_hash))
                return
            self._connection.execute(
                "INSERT INTO reports (collection,report_id,source_path,file_hash,inferred,updated_at) "
                "VALUES (?,?,?,?,?,?) ON CONFLICT(collection,source_path) DO UPDATE SET "
                "overrides=CASE WHEN reports.file_hash=excluded.file_hash THEN reports.overrides ELSE '{}' END, "
                "file_hash=excluded.file_hash,inferred=excluded.inferred,updated_at=excluded.updated_at",
                (collection, report_id, source, file_hash, json.dumps(inferred, ensure_ascii=False), time.time()),
            )

    def report_rows(self, collection: str) -> list[dict]:
        with self._lock:
            rows = self._connection.execute(
                "SELECT r.* FROM reports r JOIN manifest m ON r.collection=m.collection "
                "AND r.source_path=m.source_path AND r.file_hash=m.file_hash "
                "WHERE r.collection=? ORDER BY r.source_path", (collection,),
            ).fetchall()
        return [dict(row) for row in rows]

    def patch_report(self, collection: str, report_id: str, patch: dict) -> None:
        with self._lock, self._connection:
            row = self._connection.execute(
                "SELECT overrides FROM reports WHERE collection=? AND report_id=?",
                (collection, report_id),
            ).fetchone()
            if row is None:
                raise ValueError("Report not found in this collection")
            overrides = json.loads(row[0])
            overrides.update(patch)
            self._connection.execute(
                "UPDATE reports SET overrides=?,updated_at=? WHERE collection=? AND report_id=?",
                (json.dumps(overrides, ensure_ascii=False), time.time(), collection, report_id),
            )

    def clear_reports(self, collection: str) -> None:
        with self._lock, self._connection:
            self._connection.execute("DELETE FROM reports WHERE collection=?", (collection,))

    def save_answer_audit(self, record: dict) -> None:
        support = json.dumps(
            {
                "summary": record.get("support"),
                "claims": record.get("claims") or [],
                "feedback": record.get("feedback") or [],
                "retry": record.get("retry"),
            },
            ensure_ascii=False,
        )
        with self._lock, self._connection:
            self._connection.execute(
                "INSERT INTO answer_audits "
                "(id,collection,question,answer,citations,status,support,created_at) "
                "VALUES (?,?,?,?,?,?,?,?)",
                (
                    record["id"], record["collection"], record["question"],
                    record["answer"],
                    json.dumps(record["citations"], ensure_ascii=False),
                    record["status"], support, record["created_at"],
                ),
            )

    def list_answer_audits(
        self, collection: str | None, limit: int
    ) -> list[dict]:
        sql = "SELECT * FROM answer_audits"
        params: list = []
        if collection:
            sql += " WHERE collection = ?"
            params.append(collection)
        sql += " ORDER BY created_at DESC LIMIT ?"
        params.append(int(limit))
        with self._lock:
            rows = self._connection.execute(sql, params).fetchall()
        return [_answer_audit_row(row) for row in rows]

    def get_answer_audit(self, audit_id: str) -> dict | None:
        with self._lock:
            row = self._connection.execute(
                "SELECT * FROM answer_audits WHERE id = ?", (audit_id,)
            ).fetchone()
        return _answer_audit_row(row) if row is not None else None

    def record_evidence(
        self,
        scope: str,
        chunk_ids: Iterable[str],
        now: float,
        *,
        max_per_scope: int,
        ttl_seconds: float,
    ) -> None:
        """Remember retrieved chunk ids for one client scope."""
        ids = [str(chunk_id) for chunk_id in chunk_ids if chunk_id]
        if not scope or not ids:
            return
        cutoff = now - ttl_seconds if ttl_seconds else None
        with self._lock, self._connection:
            self._connection.executemany(
                "INSERT INTO evidence_ledger(scope, chunk_id, retrieved_at) "
                "VALUES (?, ?, ?) "
                "ON CONFLICT(scope, chunk_id) DO UPDATE SET "
                "retrieved_at = excluded.retrieved_at",
                [(scope, chunk_id, now) for chunk_id in ids],
            )
            if cutoff is not None:
                self._connection.execute(
                    "DELETE FROM evidence_ledger "
                    "WHERE scope = ? AND retrieved_at < ?",
                    (scope, cutoff),
                )
            count = self._connection.execute(
                "SELECT COUNT(*) FROM evidence_ledger WHERE scope = ?",
                (scope,),
            ).fetchone()[0]
            if count > max_per_scope:
                self._connection.execute(
                    "DELETE FROM evidence_ledger WHERE scope = ? AND chunk_id IN ("
                    "SELECT chunk_id FROM evidence_ledger WHERE scope = ? "
                    "ORDER BY retrieved_at ASC, rowid ASC LIMIT ?)",
                    (scope, scope, count - max_per_scope),
                )

    def contains_evidence(
        self, scope: str, chunk_id: str, cutoff: float | None
    ) -> bool:
        """True when *scope* retrieved *chunk_id* after *cutoff*."""
        if not scope or not chunk_id:
            return False
        with self._lock, self._connection:
            row = self._connection.execute(
                "SELECT retrieved_at FROM evidence_ledger "
                "WHERE scope = ? AND chunk_id = ?",
                (scope, chunk_id),
            ).fetchone()
            if row is None:
                return False
            if cutoff is not None and row["retrieved_at"] < cutoff:
                self._connection.execute(
                    "DELETE FROM evidence_ledger "
                    "WHERE scope = ? AND chunk_id = ?",
                    (scope, chunk_id),
                )
                return False
            return True

    def clear_evidence(self, scope: str | None = None) -> None:
        with self._lock, self._connection:
            if scope:
                self._connection.execute(
                    "DELETE FROM evidence_ledger WHERE scope = ?", (scope,)
                )
            else:
                self._connection.execute("DELETE FROM evidence_ledger")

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
