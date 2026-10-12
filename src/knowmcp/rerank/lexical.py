from __future__ import annotations

from collections.abc import Sequence

from ..models import SearchResult
from ..text import tokenize
from .base import Reranker


class LexicalReranker(Reranker):
    """Dependency-free reranker blending retrieval score with query-term overlap.

    `combined = alpha * normalized_score + (1 - alpha) * query_coverage`.
    Coverage is the fraction of (unique) query terms present in the chunk, which
    rewards exact keyword matches without an external model.
    """

    def __init__(self, alpha: float = 0.5) -> None:
        self._alpha = min(max(alpha, 0.0), 1.0)

    @property
    def name(self) -> str:
        return "lexical"

    def rerank(
        self, query: str, results: Sequence[SearchResult], top_k: int
    ) -> list[SearchResult]:
        candidates = list(results)
        if not candidates:
            return []
        query_terms = set(tokenize(query))
        normalized = _min_max([result.score for result in candidates])
        scored: list[tuple[float, SearchResult]] = []
        for result, norm_score in zip(candidates, normalized, strict=True):
            coverage = 0.0
            if query_terms:
                doc_terms = set(tokenize(result.text))
                coverage = len(query_terms & doc_terms) / len(query_terms)
            combined = self._alpha * norm_score + (1 - self._alpha) * coverage
            result.rerank_score = round(combined, 6)
            scored.append((combined, result))
        scored.sort(key=lambda item: item[0], reverse=True)
        return [result for _, result in scored[:top_k]]


def _min_max(values: Sequence[float]) -> list[float]:
    if not values:
        return []
    low = min(values)
    high = max(values)
    if high - low < 1e-12:
        return [1.0 for _ in values]
    return [(value - low) / (high - low) for value in values]
