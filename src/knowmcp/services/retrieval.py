from __future__ import annotations

import re
import unicodedata
from collections.abc import Sequence
from difflib import SequenceMatcher

from ..embeddings.base import EmbeddingProvider
from ..filters import merge_filters, parse_filter_expr
from ..indexing.precedence import has_override_cue
from ..models import ContentType, SearchFilter, SearchResult
from ..quotes import select_quote
from ..rerank import NoopReranker, Reranker
from ..vectorstore.base import SearchMode, VectorStore

_NUMBER = re.compile(r"[+-]?\d+(?:[.,]\d+)*(?:[%％])?")
_NEGATION = re.compile(r"\b(?:no|not|never|without)\b|[不无未非否]", re.IGNORECASE)
_PERIOD = str.maketrans({"。": "."})


def _near_key(text: str) -> tuple[str, str, tuple[str, ...], tuple[str, ...]] | None:
    if "|" in text:
        return None
    normalized = " ".join(unicodedata.normalize("NFKC", text).split())
    if not 100 <= len(normalized) <= 2000:
        return None
    # Only layout whitespace and equivalent full-stop styles may differ.
    # Preserve all other original characters to avoid merging distinct facts.
    strict = "".join(text.split()).translate(_PERIOD)
    return normalized.translate(_PERIOD), strict, tuple(_NUMBER.findall(text)), tuple(_NEGATION.findall(text))


def effective_mode(mode: SearchMode, supports_sparse: bool, keyword_search: bool) -> str:
    if mode == SearchMode.SPARSE and not supports_sparse:
        return "dense"
    if mode == SearchMode.HYBRID and not supports_sparse and not keyword_search:
        return "dense"
    return mode.value


class RetrievalService:
    def __init__(
        self,
        embedding: EmbeddingProvider,
        store: VectorStore,
        reranker: Reranker | None = None,
        candidate_multiplier: int = 4,
        min_score: float = 0.0,
        max_per_source: int = 0,
        max_limit: int = 20,
        max_response_chars: int = 12_000,
        near_dedup: bool = False,
        clue_slots: int = 0,
    ) -> None:
        self._embedding = embedding
        self._store = store
        self._reranker = reranker or NoopReranker()
        self._candidate_multiplier = max(1, candidate_multiplier)
        self._min_score = max(0.0, min_score)
        self._max_per_source = max(0, max_per_source)
        self._max_limit = max(0, max_limit)
        self._max_response_chars = max(0, max_response_chars)
        self._near_dedup = near_dedup
        self._clue_slots = max(0, clue_slots)

    @property
    def store(self) -> VectorStore:
        return self._store

    def read_context(
        self, collection: str, chunk_id: str, *, before: int = 1,
        after: int = 1, max_chars: int = 6000,
    ) -> dict:
        if not 0 <= before <= 5 or not 0 <= after <= 5:
            raise ValueError("before and after must be between 0 and 5")
        if not 1 <= max_chars <= 12000:
            raise ValueError("max_chars must be between 1 and 12000")
        results = self._store.read_context(collection, chunk_id, before, after)
        anchor = next((r for r in results if r.id == chunk_id), None)
        if anchor is None:
            return {"status": "not_found", "collection": collection,
                    "chunk_id": chunk_id, "count": 0, "results": [],
                    "hint": "Chunk may have been replaced or deleted; search again."}
        # Reserve budget for the anchor first, then closest neighbors; return
        # selected chunks in source order. Never lose the requested evidence.
        budget = min(max_chars, self._max_response_chars) if self._max_response_chars else max_chars
        ordered = sorted(results, key=lambda r: (abs(r.chunk_index-anchor.chunk_index), r.chunk_index))
        kept = []
        clipped = False
        for result in ordered:
            if budget <= 0:
                clipped = True
                break
            if len(result.text) > budget:
                result.text = result.text[:budget]
                result.truncated = True
                clipped = True
            budget -= len(result.text)
            kept.append(result)
        kept.sort(key=lambda r: r.chunk_index)
        return {"status": "ok", "collection": collection, "chunk_id": chunk_id,
                "count": len(kept), "truncated": clipped,
                "results": [r.model_dump(mode="json") for r in kept]}

    def read_context_by_parent(
        self, collection: str, chunk_id: str, *, max_chars: int = 6000,
    ) -> dict:
        """Return the complete parent structural unit of a chunk.

        Pages include their tables. Sections include child sections and stop at
        a same-level or higher heading. Tables return all table rows.
        Defaults to fixed-window mode for content indexed before this feature.
        """
        if not 1 <= max_chars <= 12000:
            raise ValueError("max_chars must be between 1 and 12000")
        budget = min(max_chars, self._max_response_chars) if self._max_response_chars else max_chars
        results = self._store.read_context_by_parent(collection, chunk_id, budget)
        if not results:
            return {"status": "not_found", "collection": collection,
                    "chunk_id": chunk_id, "count": 0, "results": [],
                    "hint": "Chunk may have been replaced or deleted; search again."}
        return {"status": "ok", "collection": collection, "chunk_id": chunk_id,
                "count": len(results), "parent_expansion": True,
                "results": [r.model_dump(mode="json") for r in results]}

    @property
    def reranker(self) -> Reranker:
        return self._reranker

    def _effective_limit(self, limit: int) -> int:
        """Clamp a client-requested limit to the configured hard cap."""
        if limit <= 0:
            return 0
        if self._max_limit > 0:
            return min(limit, self._max_limit)
        return limit

    def _apply_budget(self, results: list[SearchResult]) -> list[SearchResult]:
        """Clip/drop results so the total returned text fits the char budget."""
        if self._max_response_chars <= 0:
            return results
        remaining = self._max_response_chars
        kept: list[SearchResult] = []
        for result in results:
            if remaining <= 0:
                break
            if len(result.text) > remaining:
                result.text = result.text[:remaining]
                result.truncated = True
            remaining -= len(result.text)
            kept.append(result)
        return kept

    def search(
        self,
        collection: str,
        query: str,
        *,
        limit: int = 5,
        mode: SearchMode = SearchMode.HYBRID,
        content_types: Sequence[ContentType] | None = None,
        path_prefix: str | None = None,
        search_filter: SearchFilter | None = None,
        filter_expr: str | None = None,
        rerank: bool = True,
    ) -> list[SearchResult]:
        limit = self._effective_limit(limit)
        if limit <= 0:
            return []
        search_filter = self._resolve_filter(
            content_types, path_prefix, search_filter, filter_expr
        )
        candidates = limit * (self._candidate_multiplier if rerank else 1)
        results = self._query(
            collection, query, candidates, mode, search_filter
        )
        if rerank:
            ranked = self._reranker.rerank(query, results, len(results))
        else:
            ranked = sorted(results, key=lambda r: r.score, reverse=True)
        ranked = self._limit_per_source(self._dedup(ranked))
        ranked = self._reserve_clue_slots(ranked, limit)
        results = self._apply_budget(ranked[:limit])
        return self._attach_quotes(results, query)

    def search_many(
        self,
        collections: Sequence[str],
        query: str,
        *,
        limit: int = 5,
        mode: SearchMode = SearchMode.HYBRID,
        content_types: Sequence[ContentType] | None = None,
        path_prefix: str | None = None,
        search_filter: SearchFilter | None = None,
        filter_expr: str | None = None,
        rerank: bool = True,
    ) -> list[SearchResult]:
        limit = self._effective_limit(limit)
        if limit <= 0 or not collections:
            return []
        search_filter = self._resolve_filter(
            content_types, path_prefix, search_filter, filter_expr
        )
        per_collection = max(limit, 1) * (
            self._candidate_multiplier if rerank else 1
        )
        merged: list[SearchResult] = []
        for collection in collections:
            merged.extend(
                self._query(collection, query, per_collection, mode, search_filter)
            )
        if rerank:
            ranked = self._reranker.rerank(query, merged, len(merged))
        else:
            ranked = sorted(merged, key=lambda result: result.score, reverse=True)
        ranked = self._limit_per_source(self._dedup(ranked))
        results = self._apply_budget(ranked[:limit])
        return self._attach_quotes(results, query)

    def _attach_quotes(
        self, results: list[SearchResult], query: str
    ) -> list[SearchResult]:
        """Set the best query-matching span on each result."""
        for result in results:
            picked = select_quote(result.text, query)
            if picked is not None:
                result.quote, result.quote_start, result.quote_end = picked
        return results

    def _dedup(self, results: list[SearchResult]) -> list[SearchResult]:
        """Drop duplicate chunks (same text), keeping the highest-ranked one."""
        seen: set[str] = set()
        unique: list[SearchResult] = []
        similar: dict[tuple[str, str], list[tuple[str, tuple[str, ...], tuple[str, ...]]]] = {}
        for result in results:
            key = (result.text or "").strip()
            if key in seen:
                continue
            seen.add(key)
            near = _near_key(result.text) if self._near_dedup else None
            if near is not None:
                normalized, strict, numbers, negation = near
                group = similar.setdefault((result.collection, strict), [])
                if any(
                    numbers == old_numbers and negation == old_negation
                    and min(len(normalized), len(old)) / max(len(normalized), len(old)) >= 0.95
                    and SequenceMatcher(None, normalized, old, autojunk=False).ratio() >= 0.98
                    for old, old_numbers, old_negation in group
                ):
                    continue
                group.append((normalized, numbers, negation))
            unique.append(result)
        return unique

    def _reserve_clue_slots(
        self, ranked: list[SearchResult], limit: int
    ) -> list[SearchResult]:
        """Guarantee at least ``clue_slots`` cue-bearing chunks in top-``limit``.

        When fewer than ``clue_slots`` override-cue chunks land in the head
        naturally, the best-ranked cue-bearing candidate from the tail is
        swapped into the last slot (never position 0), one per distinct source.
        Chunks promoted this way get ``matched_by="clue_promoted"`` so callers
        can see they were inserted for precedence coverage, not raw relevance.
        """
        if self._clue_slots <= 0 or len(ranked) < 2:
            return ranked
        head, tail = list(ranked[:limit]), list(ranked[limit:])
        filled = sum(1 for r in head if has_override_cue(r.metadata))
        need = self._clue_slots - filled
        if need <= 0:
            return ranked
        seen_sources = {r.source_path or r.relative_path for r in head}
        for candidate in tail:
            if need <= 0:
                break
            source = candidate.source_path or candidate.relative_path
            if source in seen_sources or not has_override_cue(candidate.metadata):
                continue
            # Replace the last slot (never the top-ranked result).
            candidate.matched_by = "clue_promoted"
            head[-1] = candidate
            seen_sources.add(source)
            need -= 1
        return head + tail[len(head) - limit:] if len(head) < limit else head

    def _limit_per_source(self, results: list[SearchResult]) -> list[SearchResult]:
        """Keep at most N chunks per source document (diversity)."""
        if self._max_per_source <= 0:
            return results
        counts: dict[str, int] = {}
        kept: list[SearchResult] = []
        for result in results:
            source = result.source_path or result.relative_path
            if counts.get(source, 0) >= self._max_per_source:
                continue
            counts[source] = counts.get(source, 0) + 1
            kept.append(result)
        return kept

    def _query(
        self,
        collection: str,
        query: str,
        limit: int,
        mode: SearchMode,
        search_filter: SearchFilter | None,
    ) -> list[SearchResult]:
        dense, sparse, effective_mode = self._query_vectors(query, mode)
        results = self._store.search(
            collection,
            query_dense=dense,
            query_sparse=sparse,
            limit=limit,
            mode=effective_mode,
            search_filter=search_filter if search_filter and not search_filter.is_empty() else None,
            query_text=query,
        )
        # min_score applies to dense/sparse similarity scores only (RRF hybrid
        # scores are rank-based and not comparable to a fixed threshold).
        if self._min_score > 0 and effective_mode != SearchMode.HYBRID:
            results = [r for r in results if r.score >= self._min_score]
        return results

    def _query_vectors(self, query: str, mode: SearchMode):
        """Compute query vectors, using single-pass embed_query_full for hybrid mode."""
        dense = None
        sparse = None

        # Hybrid mode: compute both in a single pass (2-3x faster when provider supports it).
        if mode == SearchMode.HYBRID and self._embedding.supports_sparse:
            dense, sparse = self._embedding.embed_query_full(query)
        else:
            # Dense or sparse only: use dedicated methods.
            if mode in (SearchMode.DENSE, SearchMode.HYBRID):
                dense = self._embedding.embed_query(query)
            if mode == SearchMode.SPARSE and self._embedding.supports_sparse:
                sparse = self._embedding.embed_query_sparse(query)

        # Fallback: if nothing was computed, default to dense.
        if dense is None and sparse is None:
            dense = self._embedding.embed_query(query)
            mode = SearchMode.DENSE

        return dense, sparse, mode

    @staticmethod
    def _resolve_filter(
        content_types: Sequence[ContentType] | None,
        path_prefix: str | None,
        search_filter: SearchFilter | None,
        filter_expr: str | None,
    ) -> SearchFilter:
        explicit = SearchFilter(
            content_types=list(content_types) if content_types else None,
            path_prefix=path_prefix,
        )
        return merge_filters(explicit, search_filter, parse_filter_expr(filter_expr))
