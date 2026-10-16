"""Priority scheduling so background indexing does not slow queries down.

Indexing and search share one model instance and all CPU cores. A query that
arrives mid-index has to share the cores with an indexing batch. This wrapper
feeds indexing to the model in small sub-batches and does not start a new
sub-batch while any query is running. Queries never wait: they start right
away and compete with at most the one sub-batch already in flight.

(Fully serializing the model behind a lock made queries *slower*: they had to
wait for the whole in-flight sub-batch instead of sharing cores with it.)
"""

from __future__ import annotations

import threading
from collections.abc import Sequence

from .base import EmbeddingProvider, SparseVector


class _YieldGate:
    """Queries enter freely; background work waits until no query is active."""

    def __init__(self) -> None:
        self._cond = threading.Condition()
        self._active_queries = 0

    def acquire(self, high: bool) -> None:
        with self._cond:
            if high:
                self._active_queries += 1
            else:
                self._cond.wait_for(lambda: self._active_queries == 0)

    def release(self, high: bool) -> None:
        if not high:
            return
        with self._cond:
            self._active_queries -= 1
            if self._active_queries == 0:
                self._cond.notify_all()

    @property
    def active_queries(self) -> int:
        return self._active_queries


class PriorityEmbeddingProvider(EmbeddingProvider):
    def __init__(self, inner: EmbeddingProvider, index_sub_batch: int = 8) -> None:
        self._inner = inner
        self._sub_batch = max(1, index_sub_batch)
        self._gate = _YieldGate()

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

    def _run(self, high: bool, fn, *args):
        self._gate.acquire(high)
        try:
            return fn(*args)
        finally:
            self._gate.release(high)

    # ------------------------------------------------------------ index (low)

    def embed_documents(self, texts: Sequence[str]) -> list[list[float]]:
        dense, _ = self.embed_documents_full(texts)
        return dense

    def embed_documents_full(
        self, texts: Sequence[str]
    ) -> tuple[list[list[float]], list[SparseVector] | None]:
        texts = list(texts)
        if not texts:
            return [], None
        dense: list[list[float]] = []
        sparse: list[SparseVector] | None = []
        for start in range(0, len(texts), self._sub_batch):
            part = texts[start : start + self._sub_batch]
            d, s = self._run(False, self._inner.embed_documents_full, part)
            dense.extend(d)
            if s is None:
                sparse = None
            elif sparse is not None:
                sparse.extend(s)
        return dense, sparse

    def embed_sparse(self, texts: Sequence[str]) -> list[SparseVector] | None:
        if not texts:
            return None
        return self._run(False, self._inner.embed_sparse, texts)

    # ------------------------------------------------------------ query (high)

    def embed_query(self, text: str) -> list[float]:
        return self._run(True, self._inner.embed_query, text)

    def embed_query_full(self, text: str) -> tuple[list[float], SparseVector | None]:
        return self._run(True, self._inner.embed_query_full, text)

    def embed_query_sparse(self, text: str) -> SparseVector | None:
        return self._run(True, self._inner.embed_query_sparse, text)

    def health(self) -> dict:
        status = self._inner.health()
        status["priority_scheduling"] = {
            "enabled": True,
            "index_sub_batch": self._sub_batch,
            "active_queries": self._gate.active_queries,
        }
        return status

    def close(self) -> None:
        close = getattr(self._inner, "close", None)
        if callable(close):
            close()
