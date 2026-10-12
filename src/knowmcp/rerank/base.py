from __future__ import annotations

from abc import ABC, abstractmethod
from collections.abc import Sequence

from ..models import SearchResult


class Reranker(ABC):
    """Reorders retrieved candidates by a finer-grained relevance signal."""

    @property
    @abstractmethod
    def name(self) -> str: ...

    @property
    def candidate_multiplier(self) -> int:
        """How many extra candidates to fetch from the vector store per result."""
        return 4

    @abstractmethod
    def rerank(
        self, query: str, results: Sequence[SearchResult], top_k: int
    ) -> list[SearchResult]: ...

    def health(self) -> dict:
        return {"provider": self.name}


class NoopReranker(Reranker):
    @property
    def name(self) -> str:
        return "none"

    @property
    def candidate_multiplier(self) -> int:
        return 1

    def rerank(
        self, query: str, results: Sequence[SearchResult], top_k: int
    ) -> list[SearchResult]:
        return list(results)[:top_k]
