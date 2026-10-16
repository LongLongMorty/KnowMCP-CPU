from __future__ import annotations

import threading
from collections import OrderedDict
from collections.abc import Sequence

from .base import EmbeddingProvider, SparseVector


class CachedEmbeddingProvider(EmbeddingProvider):
    """Wraps a provider with an LRU cache for *query* embeddings.

    Documents are embedded in bulk during indexing and are intentionally not
    cached; only single-query vectors are, which is where repeated agent calls
    benefit most.
    """

    def __init__(self, inner: EmbeddingProvider, maxsize: int = 256) -> None:
        self._inner = inner
        self._maxsize = max(0, maxsize)
        self._lock = threading.Lock()
        self._dense: OrderedDict[str, list[float]] = OrderedDict()
        self._sparse: OrderedDict[str, SparseVector] = OrderedDict()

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

    def split_documents(self, texts: Sequence[str], *, overlap: int = 0) -> list[list[str]]:
        return self._inner.split_documents(texts, overlap=overlap)

    def _get_dense(self, text: str) -> list[float] | None:
        with self._lock:
            if text in self._dense:
                self._dense.move_to_end(text)
                return list(self._dense[text])
        return None

    def _put_dense(self, text: str, vector: list[float]) -> None:
        if self._maxsize == 0:
            return
        with self._lock:
            self._dense[text] = list(vector)
            self._dense.move_to_end(text)
            while len(self._dense) > self._maxsize:
                self._dense.popitem(last=False)

    def _get_sparse(self, text: str) -> SparseVector | None:
        with self._lock:
            if text in self._sparse:
                self._sparse.move_to_end(text)
                cached = self._sparse[text]
                return SparseVector(list(cached.indices), list(cached.values))
        return None

    def _put_sparse(self, text: str, vector: SparseVector) -> None:
        if self._maxsize == 0:
            return
        with self._lock:
            self._sparse[text] = SparseVector(list(vector.indices), list(vector.values))
            self._sparse.move_to_end(text)
            while len(self._sparse) > self._maxsize:
                self._sparse.popitem(last=False)

    def embed_documents(self, texts: Sequence[str]) -> list[list[float]]:
        return self._inner.embed_documents(texts)

    def embed_documents_full(
        self, texts: Sequence[str]
    ) -> tuple[list[list[float]], list[SparseVector] | None]:
        return self._inner.embed_documents_full(texts)

    def embed_query(self, text: str) -> list[float]:
        cached = self._get_dense(text)
        if cached is not None:
            return cached
        vector = self._inner.embed_query(text)
        self._put_dense(text, vector)
        return vector

    def embed_query_full(self, text: str) -> tuple[list[float], SparseVector | None]:
        """Check cache for both dense and sparse, compute missing ones together."""
        dense_cached = self._get_dense(text)
        sparse_cached = self._get_sparse(text) if self._inner.supports_sparse else None

        # Both cached: return immediately.
        if dense_cached is not None and (sparse_cached is not None or not self._inner.supports_sparse):
            return dense_cached, sparse_cached

        # Cache miss: compute both together (single pass when provider supports it).
        dense, sparse = self._inner.embed_query_full(text)

        # Update cache.
        if dense_cached is None:
            self._put_dense(text, dense)
        if sparse is not None and sparse_cached is None:
            self._put_sparse(text, sparse)

        return dense, sparse

    def embed_sparse(self, texts: Sequence[str]) -> list[SparseVector] | None:
        return self._inner.embed_sparse(texts)

    def embed_query_sparse(self, text: str) -> SparseVector | None:
        if not self._inner.supports_sparse:
            return None
        cached = self._get_sparse(text)
        if cached is not None:
            return cached
        vector = self._inner.embed_query_sparse(text)
        if vector is not None:
            self._put_sparse(text, vector)
        return vector

    def health(self) -> dict:
        status = self._inner.health()
        with self._lock:
            status["cache"] = {
                "enabled": self._maxsize > 0,
                "maxsize": self._maxsize,
                "dense_entries": len(self._dense),
                "sparse_entries": len(self._sparse),
            }
        return status

    def close(self) -> None:
        close = getattr(self._inner, "close", None)
        if callable(close):
            close()
