from __future__ import annotations

from abc import ABC, abstractmethod
from collections.abc import Sequence
from enum import StrEnum

from ..embeddings.base import SparseVector
from ..models import Chunk, SearchFilter, SearchResult


class SearchMode(StrEnum):
    DENSE = "dense"
    SPARSE = "sparse"
    HYBRID = "hybrid"


class VectorStore(ABC):
    """Vector database abstraction. Swap Qdrant for another backend by
    implementing this interface."""

    @abstractmethod
    def ensure_collection(
        self,
        name: str,
        *,
        dense_dim: int,
        sparse: bool = False,
        recreate: bool = False,
    ) -> None: ...

    @abstractmethod
    def list_collections(self) -> list[str]: ...

    @abstractmethod
    def delete_collection(self, name: str) -> None: ...

    @abstractmethod
    def upsert(
        self,
        chunks: Sequence[Chunk],
        dense_vectors: Sequence[Sequence[float]],
        sparse_vectors: Sequence[SparseVector] | None = None,
    ) -> int: ...

    @abstractmethod
    def delete_by_source(self, collection: str, source_path: str) -> None: ...

    @abstractmethod
    def delete_stale_by_source(
        self, collection: str, source_path: str, keep_hash: str
    ) -> None:
        """Delete stored points for *source_path* whose content hash is not
        *keep_hash* (used to replace a document's vectors without a gap)."""

    @abstractmethod
    def count(self, collection: str) -> int: ...

    @abstractmethod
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
        """``query_text`` lets backends with keyword search (SQLite FTS5) fuse
        it in; vector-only backends ignore it."""

    def source_counts(self, collection: str) -> dict[str, int] | None:
        """Stored chunks per ``source_path`` (empty dict if the collection does
        not exist). ``None`` = not supported cheaply by this backend; callers
        then skip manifest/store consistency checks."""
        return None

    def source_versions(self, collection: str) -> dict[str, dict[str, int]] | None:
        """Counts by source and file hash, or None if unsupported."""
        return None

    def health(self) -> dict:
        return {"backend": type(self).__name__}

    def read_context(
        self, collection: str, chunk_id: str, before: int, after: int
    ) -> list[SearchResult]:
        """Read an indexed chunk and same-document, same-version neighbors."""
        raise NotImplementedError("Context reading is not supported by this backend")

    def read_context_by_parent(
        self, collection: str, chunk_id: str, max_chars: int = 6000,
    ) -> list[SearchResult]:
        """Return all chunks from the same parent structural unit.

        Falls back to a fixed one-chunk window if the backend does not
        support parent-based expansion.
        """
        return self.read_context(collection, chunk_id, 1, 1)

    def close(self) -> None:
        """Release backend resources (connections, file handles). Optional."""
        return None
