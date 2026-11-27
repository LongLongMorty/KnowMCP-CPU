"""Embedded vector store: SQLite for durability + numpy matrix for search.

Why not qdrant-client's local mode: it scores in Python and commits each point
separately; measured 645 ms/query at 100k points vs ~6 ms for a numpy matrix
product over the same vectors. At this project's scale (1e4-1e5 chunks on one
PC) exact brute force is fast enough, so no ANN index is needed.

Layout (one SQLite file, all collections):
- ``chunks``: payload, normalized float32 dense vector (BLOB), sparse (JSON).
- ``chunks_fts``: FTS5 keyword index over pre-tokenized text (CJK per char).
- In memory: per collection, a float32 matrix of alive vectors, loaded lazily.

All public methods take one lock: writes are short (embedding happens before
``upsert``), and a 100k-vector search is a few milliseconds.
"""

from __future__ import annotations

import hashlib
import json
import re
import sqlite3
import threading
import time
import unicodedata
from collections.abc import Iterable, Sequence
from fnmatch import fnmatch
from pathlib import Path

import numpy as np

from ..db_schema import VECTOR_MIGRATIONS, migrate
from ..embeddings.base import SparseVector
from ..logging import get_logger
from ..models import Chunk, ContentType, SearchFilter, SearchResult, iso_time
from .base import SearchMode, VectorStore
from .facts import facts_from_chunk

logger = get_logger(__name__)

# Created separately so a platform whose SQLite lacks FTS5 still works (keyword
# search is optional and off by default).
_FTS_SCHEMA = "CREATE VIRTUAL TABLE IF NOT EXISTS chunks_fts USING fts5 (tokens)"
_FACTS_FTS_SCHEMA = (
    "CREATE VIRTUAL TABLE IF NOT EXISTS facts_fts USING fts5 "
    "(row_label, col_label, value_text, tokenize='trigram')"
)

_ROW_COLUMNS = (
    "rowid, id, collection, source_path, relative_path, content_type, "
    "chunk_index, metadata, text, modified_at, indexed_at"
)

# Same token classes as knowmcp.text.tokenize: Latin words and single CJK chars.
_FTS_TOKEN_RE = re.compile(r"[a-z0-9]+|[一-鿿]")
_CJK_RE = re.compile(r"[一-鿿]")


def fts_tokens(text: str) -> str:
    """Space-separated tokens stored in FTS5 (CJK split into characters, so
    the default unicode61 tokenizer can match Chinese)."""
    return " ".join(_FTS_TOKEN_RE.findall((text or "").lower()))


def _label_key(text: str) -> str:
    """Normalize a table label for fuzzy matching: NFKC + whitespace removed."""
    if not text:
        return ""
    return "".join(unicodedata.normalize("NFKC", text).split())


def _contiguous(rows: list, anchor_index: int) -> list:
    """The run of ``rows`` (sorted by chunk_index) with no gap around the anchor.

    A section heading that recurs later in the document ("附注" twice) yields
    the same section path; only the occurrence holding the anchor is kept.
    """
    indexes = [r["chunk_index"] for r in rows]
    if anchor_index not in indexes:
        return rows
    pos = indexes.index(anchor_index)
    lo = pos
    while lo > 0 and indexes[lo - 1] == indexes[lo] - 1:
        lo -= 1
    hi = pos
    while hi + 1 < len(indexes) and indexes[hi + 1] == indexes[hi] + 1:
        hi += 1
    return rows[lo : hi + 1]


def _like_escape(text: str) -> str:
    return text.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def fts_query(text: str) -> str | None:
    """FTS5 MATCH expression: OR of Latin words and CJK character bigrams
    (bigrams as phrases, so "草鱼" must appear adjacent, not as 草 ... 鱼)."""
    terms: list[str] = []
    run: list[str] = []

    def flush_run() -> None:
        if len(run) == 1:
            terms.append(f'"{run[0]}"')
        terms.extend(f'"{a} {b}"' for a, b in zip(run, run[1:], strict=False))
        run.clear()

    for token in _FTS_TOKEN_RE.findall((text or "").lower()):
        if _CJK_RE.fullmatch(token):
            run.append(token)
            continue
        flush_run()
        terms.append(f'"{token}"')
    flush_run()
    unique = list(dict.fromkeys(terms))
    return " OR ".join(unique) if unique else None


def _filter_sql(collection: str, search_filter: SearchFilter | None) -> tuple[str, list]:
    """WHERE clause (on alias ``c``) for the server-side part of a filter.
    Path prefix/globs stay client-side (fnmatch semantics, see _passes_path)."""
    where = ["c.collection = ?"]
    params: list = [collection]
    f = search_filter
    if f is None:
        return " AND ".join(where), params
    if f.content_types:
        where.append(f"c.content_type IN ({','.join('?' * len(f.content_types))})")
        params.extend(ct.value for ct in f.content_types)
    if f.sources:
        where.append(f"c.source_path IN ({','.join('?' * len(f.sources))})")
        params.extend(f.sources)
    if f.exclude_sources:
        where.append(f"c.source_path NOT IN ({','.join('?' * len(f.exclude_sources))})")
        params.extend(f.exclude_sources)
    for key, value in (f.metadata or {}).items():
        where.append("json_extract(c.metadata, ?) = ?")
        params.extend([f"$.{key}", value])
    for key, value in (f.metadata_exclude or {}).items():
        # Like Qdrant must_not: a missing field does not match, so it passes.
        where.append("(json_extract(c.metadata, ?) IS NULL OR json_extract(c.metadata, ?) != ?)")
        params.extend([f"$.{key}", f"$.{key}", value])
    return " AND ".join(where), params


def _has_server_filter(f: SearchFilter | None) -> bool:
    return bool(
        f
        and (f.content_types or f.sources or f.exclude_sources or f.metadata or f.metadata_exclude)
    )


def _passes_path(relative_path: str, f: SearchFilter | None) -> bool:
    if f is None:
        return True
    if f.path_prefix and not relative_path.startswith(f.path_prefix):
        return False
    if f.path_glob and not fnmatch(relative_path, f.path_glob):
        return False
    if f.exclude_path_glob and fnmatch(relative_path, f.exclude_path_glob):
        return False
    return True


def _stable_key(chunk_id: str) -> int:
    """Deterministic, content-derived tie-break key (independent of row order).

    Equal scores must not be ordered by physical matrix/insertion order, or the
    same data rebuilt in a different order yields different top-k. A 63-bit
    hash of the chunk id is stable across processes and rebuilds.
    """
    digest = hashlib.blake2b(chunk_id.encode("utf-8"), digest_size=8).digest()
    return int.from_bytes(digest, "big") & ((1 << 63) - 1)


class _Matrix:
    """Alive dense vectors of one collection, addressable by SQLite rowid."""

    def __init__(self, dim: int) -> None:
        self.dim = dim
        self.vectors = np.zeros((0, dim), dtype=np.float32)
        self.rowids = np.zeros(0, dtype=np.int64)
        self.keys = np.zeros(0, dtype=np.int64)
        self.alive = np.zeros(0, dtype=bool)
        self.size = 0
        self.dead = 0
        self.pos: dict[int, int] = {}
        self.sparse: dict[int, tuple[np.ndarray, np.ndarray]] = {}  # rowid -> (idx, val)
        self._inverted: dict[int, tuple[np.ndarray, np.ndarray]] | None = None

    def _grow(self, needed: int) -> None:
        capacity = len(self.rowids)
        if needed <= capacity:
            return
        new_cap = max(needed, capacity * 2, 1024)
        vectors = np.zeros((new_cap, self.dim), dtype=np.float32)
        vectors[: self.size] = self.vectors[: self.size]
        rowids = np.zeros(new_cap, dtype=np.int64)
        rowids[: self.size] = self.rowids[: self.size]
        keys = np.zeros(new_cap, dtype=np.int64)
        keys[: self.size] = self.keys[: self.size]
        alive = np.zeros(new_cap, dtype=bool)
        alive[: self.size] = self.alive[: self.size]
        self.vectors, self.rowids, self.keys, self.alive = vectors, rowids, keys, alive

    def put(self, rowid: int, vector: np.ndarray, sparse, key: int) -> None:
        position = self.pos.get(rowid)
        if position is None:
            self._grow(self.size + 1)
            position = self.size
            self.size += 1
            self.pos[rowid] = position
            self.rowids[position] = rowid
            self.alive[position] = True
        self.vectors[position] = vector
        self.keys[position] = key
        if sparse is not None:
            self.sparse[rowid] = sparse
        else:
            self.sparse.pop(rowid, None)
        self._inverted = None

    def remove(self, rowids: Iterable[int]) -> None:
        for rowid in rowids:
            position = self.pos.pop(rowid, None)
            if position is not None and self.alive[position]:
                self.alive[position] = False
                self.dead += 1
            self.sparse.pop(rowid, None)
        self._inverted = None
        if self.dead > 1000 and self.dead * 4 > self.size:
            self._compact()

    def _compact(self) -> None:
        keep = np.flatnonzero(self.alive[: self.size])
        self.vectors = self.vectors[keep].copy()
        self.rowids = self.rowids[keep].copy()
        self.keys = self.keys[keep].copy()
        self.alive = np.ones(len(keep), dtype=bool)
        self.size = len(keep)
        self.dead = 0
        self.pos = {int(r): i for i, r in enumerate(self.rowids)}

    def sparse_scores(self, query: SparseVector) -> np.ndarray:
        """Dot product of the query with every stored sparse vector."""
        if self._inverted is None:
            postings: dict[int, tuple[list[int], list[float]]] = {}
            for rowid, (indices, values) in self.sparse.items():
                position = self.pos.get(rowid)
                if position is None:
                    continue
                for token, weight in zip(indices.tolist(), values.tolist(), strict=False):
                    entry = postings.setdefault(token, ([], []))
                    entry[0].append(position)
                    entry[1].append(weight)
            self._inverted = {
                token: (np.asarray(p, dtype=np.int64), np.asarray(w, dtype=np.float32))
                for token, (p, w) in postings.items()
            }
        scores = np.zeros(self.size, dtype=np.float32)
        for token, weight in zip(query.indices, query.values, strict=False):
            posting = self._inverted.get(int(token))
            if posting is not None:
                np.add.at(scores, posting[0], posting[1] * float(weight))
        return scores


class _Ranking:
    """Scores of allowed vectors; ``top(k)`` sorts only the best k (argpartition).

    Ties are broken by a stable content key (never by physical row order), so the
    same corpus produced in a different order returns the same top-k.
    """

    def __init__(
        self, rowids: np.ndarray, scores: np.ndarray, keys: np.ndarray, mask: np.ndarray,
        *, positive=False,
    ):
        valid = mask & (scores > 0) if positive else mask
        positions = np.flatnonzero(valid)
        self._rowids = rowids[positions]
        self._scores = scores[positions]
        self._keys = keys[positions]

    def __len__(self) -> int:
        return len(self._scores)

    def top(self, k: int) -> tuple[np.ndarray, np.ndarray]:
        n = len(self._scores)
        k = min(k, n)
        if k <= 0:
            return self._rowids[:0], self._scores[:0]
        # Rank on scores quantized to 6 decimals: the matrix product can differ
        # by ~1 ULP between rows (BLAS row order/SIMD), which would otherwise let
        # floating noise outrank a genuinely tied vector and make top-k depend on
        # physical row order. Real score gaps are >> 1e-6; ties fall through to
        # the stable key below.
        rank = np.round(self._scores, 6)
        if k < n:
            # Find the k-th best score, then keep *every* candidate at or above it
            # so ties at the cutoff are not dropped by argpartition's arbitrary
            # k-subset. Selection among the tie group is then by stable key.
            part = np.argpartition(-rank, k - 1)
            threshold = rank[part[k - 1]]
            candidate = np.flatnonzero(rank >= threshold)
        else:
            candidate = np.arange(n)
        # Order by key ascending first, then a *stable* score sort: equal scores
        # keep key order, so the top-k never depends on physical row order.
        # (Not np.lexsort: it would promote int64 keys + float32 scores to a
        # single float64 array and lose the keys' precision.)
        candidate = candidate[np.argsort(self._keys[candidate], kind="stable")]
        order = candidate[np.argsort(-rank[candidate], kind="stable")][:k]
        return self._rowids[order], self._scores[order]


def _normalize(vector: Sequence[float]) -> np.ndarray:
    array = np.asarray(vector, dtype=np.float32)
    norm = float(np.linalg.norm(array))
    return array / norm if norm > 0 else array


def _sparse_from_json(raw: str | None):
    if not raw:
        return None
    data = json.loads(raw)
    return np.asarray(data["i"], dtype=np.int64), np.asarray(data["v"], dtype=np.float32)


class SqliteVectorStore(VectorStore):
    def __init__(self, path: str | Path, *, keyword_search: bool = False, rrf_k: int = 60) -> None:
        self._path = str(path)
        if self._path != ":memory:":
            Path(self._path).parent.mkdir(parents=True, exist_ok=True)
        self._conn = sqlite3.connect(self._path, check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._conn.create_function("label_key", 1, _label_key, deterministic=True)
        if self._path != ":memory:":
            self._conn.execute("PRAGMA journal_mode=WAL")
        self._conn.execute("PRAGMA busy_timeout=5000")
        try:
            migrate(
                self._conn,
                "vectors",
                VECTOR_MIGRATIONS,
                backup_path=None if self._path == ":memory:" else self._path,
            )
        except BaseException:
            self._conn.close()
            raise
        self._fts = self._create_fts()
        self._facts_fts = self._create_facts_fts()
        self._conn.commit()
        self._lock = threading.RLock()
        want_keyword = keyword_search and self._fts
        if keyword_search and not self._fts:
            logger.warning("keyword_search requested but SQLite FTS5 is unavailable; disabled")
        self._keyword = want_keyword
        self._rrf_k = max(1, rrf_k)
        self._matrices: dict[str, _Matrix] = {}

    def _create_fts(self) -> bool:
        try:
            self._conn.execute(_FTS_SCHEMA)
            return True
        except sqlite3.OperationalError as exc:
            logger.warning("SQLite FTS5 unavailable (%s); keyword search disabled", exc)
            return False

    def _create_facts_fts(self) -> bool:
        # trigram needs SQLite >= 3.34; without it facts are still stored and
        # can be read by chunk/page, only fuzzy label lookup is unavailable.
        try:
            self._conn.execute(_FACTS_FTS_SCHEMA)
            return True
        except sqlite3.OperationalError as exc:
            logger.warning("SQLite FTS5 trigram unavailable (%s); fact label search disabled", exc)
            return False

    def _replace_facts(self, collection: str, chunk: Chunk) -> None:
        """Rewrite the facts of one chunk (caller holds the transaction)."""
        self._delete_facts(collection, [chunk.id])
        facts = facts_from_chunk(chunk.id, chunk.text, chunk.metadata)
        for fact in facts:
            quality_json = (
                json.dumps(fact.table_quality, ensure_ascii=False)
                if fact.table_quality is not None else None
            )
            fact_id = self._conn.execute(
                "INSERT INTO facts (collection, source_path, file_hash, chunk_id, page, "
                "table_index, table_id, table_source, sheet, table_quality, row_index, "
                "row_label, col_index, col_label, value_text, value_num, unit, indexed_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    collection, chunk.source_path, chunk.file_hash, fact.chunk_id, fact.page,
                    fact.table_index, fact.table_id, fact.table_source, fact.sheet,
                    quality_json, fact.row_index, fact.row_label, fact.col_index,
                    fact.col_label, fact.value_text, fact.value_num, fact.unit,
                    chunk.indexed_at or time.time(),
                ),
            ).lastrowid
            if self._facts_fts:
                self._conn.execute(
                    "INSERT INTO facts_fts (rowid, row_label, col_label, value_text) "
                    "VALUES (?, ?, ?, ?)",
                    (fact_id, _label_key(fact.row_label), _label_key(fact.col_label),
                     fact.value_text),
                )

    def _delete_facts(self, collection: str, chunk_ids: Sequence[str]) -> None:
        """Delete the facts of the given chunks (caller holds the transaction)."""
        for start in range(0, len(chunk_ids), 500):
            part = list(chunk_ids[start : start + 500])
            marks = ",".join("?" * len(part))
            where = f"collection = ? AND chunk_id IN ({marks})"
            if self._facts_fts:
                self._conn.execute(
                    f"DELETE FROM facts_fts WHERE rowid IN (SELECT id FROM facts WHERE {where})",
                    (collection, *part),
                )
            self._conn.execute(f"DELETE FROM facts WHERE {where}", (collection, *part))

    # ------------------------------------------------------------ collections

    def _dim(self, name: str) -> int | None:
        row = self._conn.execute("SELECT dim FROM collections WHERE name = ?", (name,)).fetchone()
        return int(row["dim"]) if row else None

    def ensure_collection(
        self, name: str, *, dense_dim: int, sparse: bool = False, recreate: bool = False
    ) -> None:
        with self._lock:
            if recreate:
                self._drop(name)
            existing = self._dim(name)
            if existing is None:
                self._conn.execute(
                    "INSERT INTO collections (name, dim, sparse, created_at) VALUES (?, ?, ?, ?)",
                    (name, dense_dim, int(sparse), time.time()),
                )
                self._conn.commit()
                logger.info("Created collection '%s' (dense_dim=%d, sparse=%s)", name, dense_dim, sparse)
            elif existing != dense_dim:
                raise ValueError(
                    f"Collection '{name}' stores {existing}-dim vectors but the embedding "
                    f"model produces {dense_dim}. Recreate the collection and re-index "
                    "after switching models."
                )

    def _drop(self, name: str) -> None:
        if self._facts_fts:
            self._conn.execute(
                "DELETE FROM facts_fts WHERE rowid IN (SELECT id FROM facts WHERE collection = ?)",
                (name,),
            )
        self._conn.execute("DELETE FROM facts WHERE collection = ?", (name,))
        if self._fts:
            self._conn.execute(
                "DELETE FROM chunks_fts WHERE rowid IN (SELECT rowid FROM chunks WHERE collection = ?)",
                (name,),
            )
        self._conn.execute("DELETE FROM chunks WHERE collection = ?", (name,))
        self._conn.execute("DELETE FROM collections WHERE name = ?", (name,))
        self._conn.commit()
        self._matrices.pop(name, None)

    def list_collections(self) -> list[str]:
        with self._lock:
            rows = self._conn.execute("SELECT name FROM collections ORDER BY name").fetchall()
        return [row["name"] for row in rows]

    def delete_collection(self, name: str) -> None:
        with self._lock:
            self._drop(name)
        logger.info("Deleted collection '%s'", name)

    def _matrix(self, name: str) -> _Matrix:
        """In-memory vectors of a collection, loaded from SQLite on first use."""
        matrix = self._matrices.get(name)
        if matrix is not None:
            return matrix
        dim = self._dim(name)
        if dim is None:
            raise ValueError(f"Collection '{name}' does not exist")
        started = time.perf_counter()
        matrix = _Matrix(dim)
        rows = self._conn.execute(
            "SELECT rowid, dense, sparse, id FROM chunks WHERE collection = ? ORDER BY rowid", (name,)
        ).fetchall()
        if rows:
            # Bulk build: one join + frombuffer instead of a Python loop per vector.
            matrix.vectors = np.frombuffer(
                b"".join(row["dense"] for row in rows), dtype=np.float32
            ).reshape(len(rows), dim).copy()
            matrix.rowids = np.fromiter((row["rowid"] for row in rows), np.int64, len(rows))
            matrix.keys = np.fromiter((_stable_key(row["id"]) for row in rows), np.int64, len(rows))
            matrix.alive = np.ones(len(rows), dtype=bool)
            matrix.size = len(rows)
            matrix.pos = {int(r): i for i, r in enumerate(matrix.rowids)}
            for row in rows:
                if row["sparse"]:
                    matrix.sparse[int(row["rowid"])] = _sparse_from_json(row["sparse"])
        self._matrices[name] = matrix
        if matrix.size:
            logger.info(
                "Loaded %d vectors for '%s' in %.2fs", matrix.size, name, time.perf_counter() - started
            )
        return matrix

    # ------------------------------------------------------------ writes

    def upsert(
        self,
        chunks: Sequence[Chunk],
        dense_vectors: Sequence[Sequence[float]],
        sparse_vectors: Sequence[SparseVector] | None = None,
    ) -> int:
        if not chunks:
            return 0
        collection = chunks[0].collection
        with self._lock:
            matrix = self._matrix(collection)
            staged = []
            with self._conn:  # one transaction per batch
                for position, chunk in enumerate(chunks):
                    vector = _normalize(dense_vectors[position])
                    if vector.shape[0] != matrix.dim:
                        raise ValueError(
                            f"vector dim {vector.shape[0]} != collection dim {matrix.dim}"
                        )
                    sparse = None
                    if sparse_vectors is not None and position < len(sparse_vectors):
                        sv = sparse_vectors[position]
                        if sv.indices:
                            sparse = (np.asarray(sv.indices, np.int64), np.asarray(sv.values, np.float32))
                    sparse_json = (
                        json.dumps({"i": sparse[0].tolist(), "v": sparse[1].tolist()}) if sparse else None
                    )
                    values = (
                        chunk.source_path, chunk.relative_path, chunk.content_type.value,
                        chunk.chunk_index, chunk.file_hash, chunk.text,
                        json.dumps(chunk.metadata, ensure_ascii=False), vector.tobytes(), sparse_json,
                        chunk.modified_at, chunk.indexed_at,
                    )
                    row = self._conn.execute(
                        "SELECT rowid FROM chunks WHERE collection = ? AND id = ?", (collection, chunk.id)
                    ).fetchone()
                    if row is None:
                        rowid = self._conn.execute(
                            "INSERT INTO chunks (source_path, relative_path, content_type, chunk_index, "
                            "file_hash, text, metadata, dense, sparse, modified_at, indexed_at, "
                            "id, collection) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                            (*values, chunk.id, collection),
                        ).lastrowid
                    else:
                        rowid = int(row["rowid"])
                        self._conn.execute(
                            "UPDATE chunks SET source_path = ?, relative_path = ?, content_type = ?, "
                            "chunk_index = ?, file_hash = ?, text = ?, metadata = ?, dense = ?, "
                            "sparse = ?, modified_at = ?, indexed_at = ? WHERE rowid = ?",
                            (*values, rowid),
                        )
                        if self._fts:
                            self._conn.execute("DELETE FROM chunks_fts WHERE rowid = ?", (rowid,))
                    if self._fts:
                        self._conn.execute(
                            "INSERT INTO chunks_fts (rowid, tokens) VALUES (?, ?)",
                            (rowid, fts_tokens(chunk.text)),
                        )
                    # Update facts for the chunk
                    self._replace_facts(collection, chunk)
                    staged.append((rowid, vector, sparse, _stable_key(chunk.id)))
            # Memory only changes after the transaction committed.
            for rowid, vector, sparse, key in staged:
                matrix.put(rowid, vector, sparse, key)
        return len(chunks)

    def _delete_where(self, collection: str, clause: str, params: tuple) -> None:
        with self._lock:
            rows = self._conn.execute(
                f"SELECT rowid, id FROM chunks WHERE collection = ? AND {clause}",
                (collection, *params),
            ).fetchall()
            if not rows:
                return
            rowids = [int(r["rowid"]) for r in rows]
            chunk_ids = [r["id"] for r in rows]
            with self._conn:
                self._delete_facts(collection, chunk_ids)
                for start in range(0, len(rowids), 500):
                    part = rowids[start : start + 500]
                    marks = ",".join("?" * len(part))
                    if self._fts:
                        self._conn.execute(f"DELETE FROM chunks_fts WHERE rowid IN ({marks})", part)
                    self._conn.execute(f"DELETE FROM chunks WHERE rowid IN ({marks})", part)
            matrix = self._matrices.get(collection)
            if matrix is not None:
                matrix.remove(rowids)

    def delete_by_source(self, collection: str, source_path: str) -> None:
        self._delete_where(collection, "source_path = ?", (source_path,))

    def delete_stale_by_source(self, collection: str, source_path: str, keep_hash: str) -> None:
        # Uses the (collection, source_path) index: no full scan, cheap for new files.
        self._delete_where(collection, "source_path = ? AND file_hash != ?", (source_path, keep_hash))

    def fill_missing_times(
        self, collection: str, times: dict[str, tuple[float, float]]
    ) -> int:
        """Set modified_at / indexed_at on chunks that have none, per source
        (source_path -> (mtime, indexed_at)). Returns rows updated."""
        with self._lock:
            missing = self._conn.execute(
                "SELECT 1 FROM chunks WHERE collection = ? AND modified_at IS NULL LIMIT 1",
                (collection,),
            ).fetchone()
            if missing is None:
                return 0
            with self._conn:
                before = self._conn.total_changes
                self._conn.executemany(
                    "UPDATE chunks SET modified_at = ?, indexed_at = ? "
                    "WHERE collection = ? AND source_path = ? AND modified_at IS NULL",
                    [(m, i, collection, s) for s, (m, i) in times.items()],
                )
                return self._conn.total_changes - before

    def source_counts(self, collection: str) -> dict[str, int]:
        with self._lock:
            if self._dim(collection) is None:
                return {}
            rows = self._conn.execute(
                "SELECT source_path, COUNT(*) AS n FROM chunks WHERE collection = ? "
                "GROUP BY source_path",
                (collection,),
            ).fetchall()
        return {row["source_path"]: int(row["n"]) for row in rows}

    def source_versions(self, collection: str) -> dict[str, dict[str, int]]:
        with self._lock:
            if self._dim(collection) is None:
                return {}
            rows = self._conn.execute(
                "SELECT source_path, file_hash, COUNT(*) AS n FROM chunks "
                "WHERE collection = ? GROUP BY source_path, file_hash", (collection,),
            ).fetchall()
        result: dict[str, dict[str, int]] = {}
        for row in rows:
            result.setdefault(row["source_path"], {})[row["file_hash"]] = int(row["n"])
        return result

    def count(self, collection: str) -> int:
        with self._lock:
            if self._dim(collection) is None:
                raise ValueError(f"Collection '{collection}' does not exist")
            row = self._conn.execute(
                "SELECT COUNT(*) AS n FROM chunks WHERE collection = ?", (collection,)
            ).fetchone()
        return int(row["n"])

    # ------------------------------------------------------------ search

    def search(
        self,
        collection: str,
        *,
        query_dense: Sequence[float] | None,
        query_sparse: SparseVector | None,
        limit: int,
        mode: SearchMode = SearchMode.HYBRID,
        search_filter: SearchFilter | None = None,
        query_text: str | None = None,
    ) -> list[SearchResult]:
        if limit <= 0:
            return []
        with self._lock:
            matrix = self._matrix(collection)
            if matrix.size == 0:
                return []
            mask = matrix.alive[: matrix.size].copy()
            if _has_server_filter(search_filter):
                where, params = _filter_sql(collection, search_filter)
                allowed = np.fromiter(
                    (r[0] for r in self._conn.execute(f"SELECT c.rowid FROM chunks c WHERE {where}", params)),
                    dtype=np.int64,
                )
                if allowed.size == 0:
                    return []
                # kind="table": lookup table over the rowid range, much faster
                # than the default sort-based isin for large integer sets.
                mask &= np.isin(matrix.rowids[: matrix.size], allowed, kind="table")
            has_sparse = query_sparse is not None and bool(query_sparse.indices)
            pool = max(limit * 4, 50)  # per-list depth fed into RRF

            dense_ranked = None
            if query_dense is not None:
                q = _normalize(query_dense)
                dense_ranked = self._rank(matrix, matrix.vectors[: matrix.size] @ q, mask)
            lists: dict[str, list[tuple[int, float]]] = {}
            if mode is SearchMode.SPARSE and has_sparse:
                ranked = self._rank(matrix, matrix.sparse_scores(query_sparse), mask, positive=True)
                return self._results(collection, ranked, limit, search_filter, "sparse")
            if mode is SearchMode.HYBRID:
                if dense_ranked is not None:
                    lists["dense"] = self._take(collection, dense_ranked, pool, search_filter)
                if has_sparse:
                    ranked = self._rank(matrix, matrix.sparse_scores(query_sparse), mask, positive=True)
                    lists["sparse"] = self._take(collection, ranked, pool, search_filter)
                elif self._keyword and query_text:
                    lists["keyword"] = self._keyword_hits(collection, query_text, pool, search_filter)
                if len([v for v in lists.values() if v]) > 1:
                    return self._rrf(collection, lists, limit)
            if dense_ranked is None:
                return []
            return self._results(collection, dense_ranked, limit, search_filter, "dense")

    @staticmethod
    def _rank(matrix: _Matrix, scores: np.ndarray, mask: np.ndarray, *, positive: bool = False):
        size = matrix.size
        return _Ranking(matrix.rowids[:size], scores, matrix.keys[:size], mask, positive=positive)

    def _fetch(self, rowids: Sequence[int]) -> dict[int, sqlite3.Row]:
        rows: dict[int, sqlite3.Row] = {}
        for start in range(0, len(rowids), 500):
            part = [int(r) for r in rowids[start : start + 500]]
            marks = ",".join("?" * len(part))
            for row in self._conn.execute(
                f"SELECT {_ROW_COLUMNS} FROM chunks WHERE rowid IN ({marks})", part
            ):
                rows[int(row["rowid"])] = row
        return rows

    def _take(self, collection: str, ranked, n: int, f: SearchFilter | None) -> list[tuple[int, float]]:
        """Top *n* (rowid, score) that also pass the client-side path filter.
        Keeps reading down the ranking, so a path filter never returns fewer
        than *n* results while matches exist."""
        if not (f and f.has_client_side):
            rowids, scores = ranked.top(n)
            return [(int(r), float(s)) for r, s in zip(rowids, scores, strict=False)]
        depth = max(n * 4, 200)
        while True:
            rowids, scores = ranked.top(depth)
            rows = self._fetch(rowids)
            kept = [
                (int(r), float(s))
                for r, s in zip(rowids, scores, strict=False)
                if (row := rows.get(int(r))) is not None and _passes_path(row["relative_path"], f)
            ]
            if len(kept) >= n or depth >= len(ranked):
                return kept[:n]
            depth *= 4

    def _keyword_hits(self, collection: str, text: str, n: int, f: SearchFilter | None):
        if not self._fts:
            return []
        match = fts_query(text)
        if not match:
            return []
        where, params = _filter_sql(collection, f)
        sql = (
            "SELECT c.rowid AS rowid, c.relative_path AS rp, bm25(chunks_fts) AS s "
            "FROM chunks_fts JOIN chunks c ON c.rowid = chunks_fts.rowid "
            f"WHERE chunks_fts MATCH ? AND {where} ORDER BY s LIMIT ?"
        )
        depth = n * 4 if f and f.has_client_side else n
        try:
            rows = self._conn.execute(sql, [match, *params, depth]).fetchall()
        except sqlite3.OperationalError as exc:  # malformed MATCH expression
            logger.debug("FTS query failed for %r: %s", text, exc)
            return []
        hits = [(int(r["rowid"]), -float(r["s"])) for r in rows if _passes_path(r["rp"], f)]
        return hits[:n]

    def _to_results(self, collection: str, scored, matched: dict[int, str]) -> list[SearchResult]:
        rows = self._fetch([rowid for rowid, _ in scored])
        results = []
        for rowid, score in scored:
            row = rows.get(rowid)
            if row is None:
                continue
            results.append(
                SearchResult(
                    id=row["id"],
                    score=score,
                    text=row["text"],
                    collection=row["collection"] or collection,
                    source_path=row["source_path"],
                    relative_path=row["relative_path"],
                    content_type=ContentType(row["content_type"]),
                    chunk_index=int(row["chunk_index"]),
                    metadata=json.loads(row["metadata"] or "{}"),
                    matched_by=matched.get(rowid, "dense"),
                    modified_at=iso_time(row["modified_at"]),
                    indexed_at=iso_time(row["indexed_at"]),
                )
            )
        return results

    def _results(self, collection, ranked, limit, f, matched_by: str) -> list[SearchResult]:
        scored = self._take(collection, ranked, limit, f)
        return self._to_results(collection, scored, {rowid: matched_by for rowid, _ in scored})

    def _rrf(self, collection: str, lists: dict[str, list[tuple[int, float]]], limit: int):
        fused: dict[int, float] = {}
        sources: dict[int, set[str]] = {}
        for name, hits in lists.items():
            for rank, (rowid, _) in enumerate(hits, start=1):
                fused[rowid] = fused.get(rowid, 0.0) + 1.0 / (self._rrf_k + rank)
                sources.setdefault(rowid, set()).add(name)
        best = sorted(fused.items(), key=lambda item: item[1], reverse=True)[:limit]
        matched = {r: ("hybrid" if len(sources[r]) > 1 else next(iter(sources[r]))) for r, _ in best}
        return self._to_results(collection, best, matched)

    # ------------------------------------------------------------ misc

    def lookup_facts(
        self,
        collection: str,
        row: str,
        col: str,
        source: str | None = None,
        page: int | None = None,
        limit: int = 20,
        include_abstain: bool = False,
        include_review: bool = False,
        table_id: str | None = None,
    ) -> list[dict]:
        """Table cells whose row and column labels contain ``row`` / ``col``.

        A term of >= 3 characters uses the facts_fts trigram index (when
        available); shorter terms, which trigram cannot match, use LIKE. Both
        are substring matches, so results are the same either way.

        Labels and terms are compared after NFKC + whitespace removal
        (``_label_key``), so "1年以内" matches "1 年以内" and "1-2年" matches
        "1－2 年" (fullwidth hyphen normalized to ASCII).

        ``row`` / ``col`` may hold several "/"-separated parts, each of which
        must appear in that label: col="期末/坏账准备" matches the column
        "期末余额 坏账准备 金额".  A group path such as "累计折旧/本期计提"
        still matches the row label it came from.
        """
        limit = max(1, min(int(limit), 50))
        where = ["f.collection = ?"]
        params: list = [collection]
        match_terms = []
        for column, raw in (("row_label", row), ("col_label", col)):
            for part in (raw or "").split("/"):
                term = _label_key(part)
                if not term:
                    continue
                if self._facts_fts and len(term) >= 3:
                    match_terms.append(f'{column}:"{term.replace(chr(34), chr(34) * 2)}"')
                else:
                    where.append(f"label_key(f.{column}) LIKE ? ESCAPE '\\'")
                    params.append(f"%{_like_escape(term)}%")
        if match_terms:
            where.append("f.id IN (SELECT rowid FROM facts_fts WHERE facts_fts MATCH ?)")
            params.append(" AND ".join(match_terms))
        if source:
            where.append("f.source_path LIKE ? ESCAPE '\\'")
            params.append(f"%{_like_escape(source)}%")
        if page is not None:
            where.append("f.page = ?")
            params.append(int(page))
        if table_id:
            where.append("f.table_id = ?")
            params.append(table_id)
        if not include_abstain:
            where.append(
                "(f.table_quality IS NULL OR "
                "json_extract(f.table_quality, '$.status') != 'abstain')"
            )
        sql = (
            "SELECT f.value_text, f.value_num, f.unit, f.source_path, f.page, f.table_index, "
            "f.table_id, f.table_source, f.sheet, f.table_quality, f.row_index, f.row_label, "
            "f.col_label, f.chunk_id FROM facts f WHERE "
            + " AND ".join(where)
            # Shorter labels first: a closer match to the query terms.
            + " ORDER BY length(f.row_label) + length(f.col_label), f.source_path, f.page,"
            " f.table_index, f.row_index, f.col_index LIMIT ?"
        )
        params.append(limit)
        with self._lock:
            rows = self._conn.execute(sql, params).fetchall()

        def parse_quality(raw):
            if not raw:
                return None
            try:
                value = json.loads(raw)
            except (TypeError, ValueError):
                return None
            return value if isinstance(value, dict) else None

        results = []
        for r in rows:
            quality = parse_quality(r["table_quality"])
            review = bool(
                quality and quality.get("status") in {"review", "abstain"}
            )
            # A warning field is not enough: readers quote the value and skip
            # the flag.  Withhold the number unless the caller explicitly asks
            # for unverified values.
            suppressed = review and not include_review
            results.append(
                {
                    "value": None if suppressed else r["value_text"],
                    "value_num": None if suppressed else r["value_num"],
                    "unit": r["unit"],
                    "review_required": review,
                    "suppressed": suppressed,
                    "table_quality": quality,
                    "citation": {
                        "source_path": r["source_path"],
                        "page": r["page"],
                        "table_index": r["table_index"],
                        "table_id": r["table_id"],
                        "table_source": r["table_source"],
                        "sheet": r["sheet"],
                        "table_quality": quality,
                        "row_index": r["row_index"],
                        "row_label": r["row_label"],
                        "col_label": r["col_label"],
                        "chunk_id": r["chunk_id"],
                    },
                }
            )
        return results

    def read_context_by_parent(
        self,
        collection: str,
        chunk_id: str,
        max_chars: int = 6000,
    ) -> list[SearchResult]:
        """Return all chunks from the same parent structural unit.

        The parent kind is encoded in ``metadata.parent_kind`` (table / page /
        slide / sheet / section); the parent is identified by ``parent_key``.
        A page includes its tables. A section includes its child sections and
        stops at the next heading of the same or a higher level (so
        '第3章 > 3.1' expands into '3.1 > 3.1.1' but not into '3.2').

        When no ``parent_key`` is present (old indexed content) the method
        falls back to a one-chunk-each-side fixed window.  When the parent
        content exceeds ``max_chars`` the anchor is returned first (never
        truncated) and the nearest siblings fill the remaining budget.
        """
        with self._lock:
            anchor_row = self._conn.execute(
                "SELECT rowid, source_path, file_hash, chunk_index, metadata, text "
                "FROM chunks WHERE collection = ? AND id = ?",
                (collection, chunk_id),
            ).fetchone()
            if anchor_row is None:
                return []
            meta = json.loads(anchor_row["metadata"])
            parent_key = meta.get("parent_key")
            if not parent_key:
                return self.read_context(collection, chunk_id, 1, 1)
            kind = meta.get("parent_kind")
            # A page parent also shows the page's tables (indexed separately
            # after bbox subtraction); a section parent includes its child
            # sections ("A > A.1" under "A") but never a sibling or a higher one.
            if kind == "page":
                child = f"{_like_escape(parent_key)}:table:%"
            elif kind == "section":
                child = f"{_like_escape(parent_key)} > %"
            else:
                child = None
            sql = (
                "SELECT rowid, chunk_index, metadata, text FROM chunks "
                "WHERE collection = ? AND source_path = ? AND file_hash = ? AND "
            )
            params: list = [collection, anchor_row["source_path"], anchor_row["file_hash"]]
            if child is None:
                sql += "json_extract(metadata, '$.parent_key') = ?"
                params.append(parent_key)
            else:
                sql += ("(json_extract(metadata, '$.parent_key') = ? "
                        "OR json_extract(metadata, '$.parent_key') LIKE ? ESCAPE '\\')")
                params += [parent_key, child]
            sibling_rows = self._conn.execute(sql + " ORDER BY chunk_index", params).fetchall()
            if kind == "section":
                sibling_rows = _contiguous(sibling_rows, anchor_row["chunk_index"])
            if not sibling_rows:
                return self.read_context(collection, chunk_id, 1, 1)
            total_chars = sum(len(r["text"]) for r in sibling_rows)
            if total_chars <= max_chars:
                return self._to_results(
                    collection,
                    [(r["rowid"], 0.0) for r in sibling_rows],
                    {r["rowid"]: "parent" for r in sibling_rows},
                )
            # Exceeds budget: anchor first, then nearest siblings.
            anchor_ridx = anchor_row["chunk_index"]
            ordered = sorted(
                sibling_rows,
                key=lambda r: (abs(r["chunk_index"] - anchor_ridx), r["chunk_index"]),
            )
            kept_rowids: list[int] = []
            budget = max_chars
            for r in ordered:
                tlen = len(r["text"])
                if r["rowid"] == anchor_row["rowid"]:
                    kept_rowids.append(r["rowid"])
                    budget = max(0, budget - tlen)
                elif tlen <= budget:
                    kept_rowids.append(r["rowid"])
                    budget -= tlen
                if budget == 0:
                    break
            kept_set = set(kept_rowids)
            final = [r for r in sibling_rows if r["rowid"] in kept_set]
            return self._to_results(
                collection,
                [(r["rowid"], 0.0) for r in final],
                {r["rowid"]: "parent" for r in final},
            )

    def read_context(self, collection, chunk_id, before, after) -> list[SearchResult]:
        with self._lock:
            anchor = self._conn.execute(
                "SELECT source_path, file_hash, chunk_index FROM chunks "
                "WHERE collection = ? AND id = ?", (collection, chunk_id)
            ).fetchone()
            if anchor is None:
                return []
            rows = self._conn.execute(
                "SELECT rowid FROM chunks WHERE collection = ? AND source_path = ? "
                "AND file_hash = ? AND chunk_index BETWEEN ? AND ? ORDER BY chunk_index",
                (collection, anchor["source_path"], anchor["file_hash"],
                 anchor["chunk_index"] - before, anchor["chunk_index"] + after),
            ).fetchall()
            return self._to_results(
                collection, [(row["rowid"], 0.0) for row in rows],
                {row["rowid"]: "context" for row in rows},
            )

    def warm(self) -> None:
        """Load every collection's vectors into memory (background preload),
        so the first search does not pay the load (~5s per 100k vectors)."""
        for name in self.list_collections():
            with self._lock:
                self._matrix(name)

    def health(self) -> dict:
        try:
            with self._lock:
                collections = self.list_collections()
                loaded = {name: m.size - m.dead for name, m in self._matrices.items()}
            return {
                "backend": "sqlite",
                "status": "ok",
                "path": self._path,
                "collections": collections,
                "loaded_vectors": loaded,
                "keyword_search": self._keyword,
            }
        except Exception as exc:  # noqa: BLE001
            return {"backend": "sqlite", "status": "error", "detail": str(exc)}

    def close(self) -> None:
        with self._lock:
            try:
                self._conn.close()
            except Exception:  # noqa: BLE001
                logger.debug("Failed to close SQLite store", exc_info=True)
            self._matrices.clear()
