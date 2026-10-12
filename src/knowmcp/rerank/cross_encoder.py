from __future__ import annotations

import os
import threading
from collections.abc import Sequence

from ..logging import get_logger
from ..models import SearchResult
from .base import Reranker

logger = get_logger(__name__)


class CrossEncoderReranker(Reranker):
    """Cross-encoder reranker backed by sentence-transformers (e.g. BGE reranker).

    The model is loaded lazily; import/instantiation errors surface on first use.
    """

    def __init__(
        self,
        model_name: str = "BAAI/bge-reranker-v2-m3",
        device: str = "cpu",
        batch_size: int = 16,
        max_length: int = 512,
        local_files_only: bool = True,
    ) -> None:
        self._model_name = model_name
        self._device = device
        self._batch_size = batch_size
        self._max_length = max_length
        self._local_files_only = local_files_only
        if local_files_only:
            os.environ.setdefault("HF_HUB_OFFLINE", "1")
            os.environ.setdefault("TRANSFORMERS_OFFLINE", "1")
        self._model = None
        self._lock = threading.Lock()

    @property
    def name(self) -> str:
        return "cross-encoder"

    @property
    def model_name(self) -> str:
        return self._model_name

    def _load(self):
        if self._model is not None:
            return self._model
        with self._lock:
            if self._model is None:
                from sentence_transformers import CrossEncoder

                self._model = CrossEncoder(
                    self._model_name,
                    device=self._device,
                    max_length=self._max_length,
                    local_files_only=self._local_files_only,
                )
        return self._model

    def rerank(
        self, query: str, results: Sequence[SearchResult], top_k: int
    ) -> list[SearchResult]:
        candidates = list(results)
        if not candidates:
            return []
        model = self._load()
        pairs = [(query, result.text) for result in candidates]
        scores = model.predict(
            pairs, batch_size=self._batch_size, show_progress_bar=False
        )
        scored: list[tuple[float, SearchResult]] = []
        for score, result in zip(scores, candidates, strict=True):
            result.rerank_score = float(score)
            scored.append((float(score), result))
        scored.sort(key=lambda item: item[0], reverse=True)
        return [result for _, result in scored[:top_k]]

    def health(self) -> dict:
        return {
            "provider": self.name,
            "model": self._model_name,
            "loaded": self._model is not None,
            "device": self._device,
        }
