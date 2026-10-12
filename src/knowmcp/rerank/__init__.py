from __future__ import annotations

from ..config import RerankSettings
from .base import NoopReranker, Reranker
from .cross_encoder import CrossEncoderReranker
from .lexical import LexicalReranker

__all__ = [
    "Reranker",
    "NoopReranker",
    "LexicalReranker",
    "CrossEncoderReranker",
    "build_reranker",
]


def build_reranker(settings: RerankSettings) -> Reranker:
    if not settings.enabled:
        return NoopReranker()
    provider = settings.provider.lower()
    if provider in {"none", "noop", "off"}:
        return NoopReranker()
    if provider in {"lexical", "bm25", "overlap"}:
        return LexicalReranker(alpha=settings.alpha)
    if provider in {"cross-encoder", "cross_encoder", "crossencoder"}:
        return CrossEncoderReranker(
            model_name=settings.model_name,
            device=settings.device,
            batch_size=settings.batch_size,
            local_files_only=settings.local_files_only,
        )
    raise ValueError(
        f"Unknown rerank provider '{settings.provider}'. "
        "Available: none, lexical, cross-encoder"
    )
