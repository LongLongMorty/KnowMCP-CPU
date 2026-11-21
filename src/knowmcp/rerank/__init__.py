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
    if provider in {"onnx", "onnx-cross-encoder", "onnx_cross_encoder"}:
        from .onnx_cross_encoder import OnnxCrossEncoderReranker

        return OnnxCrossEncoderReranker(
            onnx_path=settings.onnx_path,
            tokenizer_path=settings.tokenizer_path,
            batch_size=settings.batch_size,
            max_length=settings.max_length,
            num_threads=settings.num_threads,
        )
    raise ValueError(
        f"Unknown rerank provider '{settings.provider}'. "
        "Available: none, lexical, cross-encoder, onnx-cross-encoder"
    )
