from __future__ import annotations

import hashlib
import sqlite3
import threading
import time
from array import array
from collections.abc import Sequence
from pathlib import Path

from ..logging import get_logger
from .base import EmbeddingProvider, SparseVector

logger = get_logger(__name__)

# float32 / int32 blobs — portable within a machine, no pickle.
_DENSE_TYPECODE = "f"
_INDEX_TYPECODE = "i"

_MAX_SELECT_VARS = 400


def text_hash(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


class EmbeddingDiskCache:
    """SQLite-backed cache for *document* embeddings.

    Re-indexing a file that changed by a byte currently re-embeds every chunk
    (chunk IDs are derived from the file hash). This cache keys vectors by
    ``sha256(chunk text)`` + a config fingerprint, so unchanged text is embedded
    once and reused across files, edits and collections.
    """

    def __init__(
        self,
        db_path: Path | None,
        *,
        fingerprint: str,
        maxsize: int = 0,
    ) -> None:
        self._fingerprint = fingerprint
        self._maxsize = max(0, maxsize)
        self._lock = threading.Lock()
        self._conn: sqlite3.Connection | None = None
        if db_path is not None:
            try:
                db_path.parent.mkdir(parents=True, exist_ok=True)
                self._conn = sqlite3.connect(str(db_path), check_same_thread=False)
                self._conn.execute(
                    "CREATE TABLE IF NOT EXISTS embedding_cache ("
                    "text_hash TEXT NOT NULL, fingerprint TEXT NOT NULL, "
                    "dim INTEGER NOT NULL, dense BLOB NOT NULL, "
                    "sparse_index BLOB, sparse_value BLOB, created_at REAL NOT NULL, "
                    "PRIMARY KEY (text_hash, fingerprint))"
                )
                self._conn.commit()
            except Exception as exc:  # noqa: BLE001
                logger.warning("Embedding disk cache disabled (%s)", exc)
                self._conn = None

    @property
    def persistent(self) -> bool:
        return self._conn is not None

    def get_many(
        self, hashes: Sequence[str]
    ) -> list[tuple[list[float], SparseVector | None] | None]:
        results: list[tuple[list[float], SparseVector | None] | None] = [None] * len(
            hashes
        )
        if self._conn is None or not hashes:
            return results
        unique = list(dict.fromkeys(hashes))
        rows: dict[str, tuple] = {}
        with self._lock:
            try:
                for start in range(0, len(unique), _MAX_SELECT_VARS):
                    part = unique[start : start + _MAX_SELECT_VARS]
                    marks = ",".join("?" * len(part))
                    cursor = self._conn.execute(
                        "SELECT text_hash, dense, sparse_index, sparse_value "
                        f"FROM embedding_cache WHERE fingerprint = ? "
                        f"AND text_hash IN ({marks})",
                        (self._fingerprint, *part),
                    )
                    for row in cursor.fetchall():
                        rows[row[0]] = row
            except Exception:  # noqa: BLE001
                return results
        for position, key in enumerate(hashes):
            row = rows.get(key)
            if row is None:
                continue
            try:
                results[position] = self._decode(row)
            except Exception:  # noqa: BLE001
                results[position] = None
        return results

    def put_many(
        self,
        entries: Sequence[tuple[str, Sequence[float], SparseVector | None]],
    ) -> None:
        if self._conn is None or not entries:
            return
        now = time.time()
        payload = []
        for key, dense, sparse in entries:
            sparse_index = None
            sparse_value = None
            if sparse is not None and sparse.indices:
                sparse_index = array(_INDEX_TYPECODE, sparse.indices).tobytes()
                sparse_value = array(_DENSE_TYPECODE, sparse.values).tobytes()
            payload.append(
                (
                    key,
                    self._fingerprint,
                    len(dense),
                    array(_DENSE_TYPECODE, dense).tobytes(),
                    sparse_index,
                    sparse_value,
                    now,
                )
            )
        with self._lock:
            try:
                self._conn.executemany(
                    "INSERT OR REPLACE INTO embedding_cache "
                    "(text_hash, fingerprint, dim, dense, sparse_index, "
                    "sparse_value, created_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
                    payload,
                )
                self._evict_locked()
                self._conn.commit()
            except Exception:  # noqa: BLE001
                pass

    def _evict_locked(self) -> None:
        if self._conn is None or self._maxsize <= 0:
            return
        self._conn.execute(
            "DELETE FROM embedding_cache WHERE fingerprint = ? AND rowid NOT IN ("
            "SELECT rowid FROM embedding_cache WHERE fingerprint = ? "
            "ORDER BY created_at DESC, rowid DESC LIMIT ?)",
            (self._fingerprint, self._fingerprint, self._maxsize),
        )

    @staticmethod
    def _decode(row: tuple) -> tuple[list[float], SparseVector | None]:
        _, dense_blob, sparse_index, sparse_value = row
        dense = array(_DENSE_TYPECODE)
        dense.frombytes(dense_blob)
        sparse: SparseVector | None = None
        if sparse_index is not None and sparse_value is not None:
            indices = array(_INDEX_TYPECODE)
            indices.frombytes(sparse_index)
            values = array(_DENSE_TYPECODE)
            values.frombytes(sparse_value)
            sparse = SparseVector(indices=list(indices), values=list(values))
        return list(dense), sparse

    def close(self) -> None:
        with self._lock:
            if self._conn is not None:
                try:
                    self._conn.close()
                finally:
                    self._conn = None

    def health(self) -> dict:
        entries = 0
        if self._conn is not None:
            with self._lock:
                try:
                    row = self._conn.execute(
                        "SELECT COUNT(*) FROM embedding_cache WHERE fingerprint = ?",
                        (self._fingerprint,),
                    ).fetchone()
                    entries = int(row[0]) if row else 0
                except Exception:  # noqa: BLE001
                    entries = 0
        return {
            "persistent": self._conn is not None,
            "maxsize": self._maxsize,
            "entries": entries,
        }


class DiskCachedEmbeddingProvider(EmbeddingProvider):
    """Wraps a provider with the document-embedding disk cache.

    Only :meth:`embed_documents_full` is cached; queries and single-text calls
    delegate straight through (the LRU query cache handles those separately).
    """

    def __init__(
        self,
        inner: EmbeddingProvider,
        *,
        cache: EmbeddingDiskCache,
    ) -> None:
        self._inner = inner
        self._cache = cache

    @property
    def inner(self) -> EmbeddingProvider:
        return self._inner

    @property
    def model_name(self) -> str:
        return self._inner.model_name

    @property
    def dimension(self) -> int:
        return self._inner.dimension

    @property
    def supports_sparse(self) -> bool:
        return self._inner.supports_sparse

    @property
    def max_length(self) -> int:
        return self._inner.max_length

    def embed_documents(self, texts: Sequence[str]) -> list[list[float]]:
        dense, _ = self.embed_documents_full(texts)
        return dense

    def embed_documents_full(
        self, texts: Sequence[str]
    ) -> tuple[list[list[float]], list[SparseVector] | None]:
        if not texts:
            return [], None
        hashes = [text_hash(text) for text in texts]
        cached = self._cache.get_many(hashes)
        misses = [index for index, value in enumerate(cached) if value is None]
        if misses:
            pending = [texts[index] for index in misses]
            dense, sparse = self._inner.embed_documents_full(pending)
            fresh: list[tuple[str, Sequence[float], SparseVector | None]] = []
            for position, index in enumerate(misses):
                vector = list(dense[position])
                sparse_vector = sparse[position] if sparse is not None else None
                cached[index] = (vector, sparse_vector)
                fresh.append((hashes[index], vector, sparse_vector))
            self._cache.put_many(fresh)
        resolved: list[tuple[list[float], SparseVector | None]] = []
        for value in cached:
            if value is None:  # pragma: no cover - defensive
                raise RuntimeError("embedding cache returned an unresolved entry")
            resolved.append(value)
        dense_out = [value[0] for value in resolved]
        if self._inner.supports_sparse:
            sparse_out = [
                value[1] if value[1] is not None else SparseVector([], [])
                for value in resolved
            ]
        else:
            sparse_out = None
        return dense_out, sparse_out

    def embed_query(self, text: str) -> list[float]:
        return self._inner.embed_query(text)

    def embed_query_full(self, text: str) -> tuple[list[float], SparseVector | None]:
        """Delegate so a downstream single-pass provider is not split into two."""
        return self._inner.embed_query_full(text)

    def embed_sparse(self, texts: Sequence[str]) -> list[SparseVector] | None:
        return self._inner.embed_sparse(texts)

    def embed_query_sparse(self, text: str) -> SparseVector | None:
        return self._inner.embed_query_sparse(text)

    def close(self) -> None:
        self._cache.close()
        close = getattr(self._inner, "close", None)
        if callable(close):
            close()

    def health(self) -> dict:
        status = self._inner.health()
        status["disk_cache"] = self._cache.health()
        return status
