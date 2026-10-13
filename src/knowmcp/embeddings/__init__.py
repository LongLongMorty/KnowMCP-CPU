from __future__ import annotations

import hashlib
from pathlib import Path

from ..config import EmbeddingSettings
from .base import EmbeddingProvider, SparseVector
from .bge import BgeM3EmbeddingProvider
from .cache import CachedEmbeddingProvider
from .disk_cache import DiskCachedEmbeddingProvider, EmbeddingDiskCache
from .hashing import HashingEmbeddingProvider
from .llama_cpp import LlamaCppEmbeddingProvider
from .priority import PriorityEmbeddingProvider

__all__ = [
    "EmbeddingProvider",
    "SparseVector",
    "BgeM3EmbeddingProvider",
    "HashingEmbeddingProvider",
    "LlamaCppEmbeddingProvider",
    "CachedEmbeddingProvider",
    "DiskCachedEmbeddingProvider",
    "PriorityEmbeddingProvider",
    "EmbeddingDiskCache",
    "build_embedding_provider",
]

_REGISTRY = {
    "bge-m3": BgeM3EmbeddingProvider,
    "bge": BgeM3EmbeddingProvider,
    # Generic sentence-transformers model (dense only — no BGE sparse path).
    "sentence-transformers": BgeM3EmbeddingProvider,
    "st": BgeM3EmbeddingProvider,
    "hashing": HashingEmbeddingProvider,
    # GGUF via llama.cpp (llama-cpp-python); see LlamaCppEmbeddingProvider.
    "llama-cpp": LlamaCppEmbeddingProvider,
    "llamacpp": LlamaCppEmbeddingProvider,
    "gguf": LlamaCppEmbeddingProvider,
}

# Aliases that load any sentence-transformers model and never use sparse.
_GENERIC_ST = {"sentence-transformers", "st"}
_LLAMA_CPP = {"llama-cpp", "llamacpp", "gguf"}


def embedding_fingerprint(settings: EmbeddingSettings) -> str:
    """Fingerprint of everything that changes a document vector.

    Stored alongside cached vectors so switching model/dimension/sparse/
    normalization simply misses instead of returning stale vectors.
    """
    provider = settings.provider.lower()
    sparse = settings.sparse and provider not in _GENERIC_ST
    raw = "|".join(
        str(part)
        for part in (
            provider,
            settings.model_name,
            settings.model_path,
            settings.dimension,
            settings.hash_dimension,
            sparse,
            settings.normalize,
            settings.normalize_text,
            settings.max_length,
        )
    )
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def build_embedding_provider(
    settings: EmbeddingSettings,
    *,
    cache_dir: Path | None = None,
) -> EmbeddingProvider:
    provider = settings.provider.lower()
    if provider not in _REGISTRY:
        raise ValueError(
            f"Unknown embedding provider '{settings.provider}'. "
            f"Available: {', '.join(sorted(_REGISTRY))}"
        )
    if provider == "hashing":
        inner: EmbeddingProvider = HashingEmbeddingProvider(
            dimension=settings.hash_dimension,
            normalize_text=settings.normalize_text,
        )
    elif provider in _LLAMA_CPP:
        inner = LlamaCppEmbeddingProvider(
            settings.model_path or settings.model_name,
            n_threads=settings.n_threads,
            n_ctx=settings.n_ctx,
            n_batch=settings.n_batch,
            dimension=settings.dimension,
            normalize_vectors=settings.normalize,
            normalize_text=settings.normalize_text,
            query_prompt=settings.query_prompt,
            query_prompt_name=settings.query_prompt_name,
        )
    else:
        inner = BgeM3EmbeddingProvider(
            model_name=settings.model_name,
            device=settings.device,
            batch_size=settings.batch_size,
            normalize=settings.normalize,
            sparse=settings.sparse and provider not in _GENERIC_ST,
            max_length=settings.max_length,
            dimension=settings.dimension,
            trust_remote_code=settings.trust_remote_code,
            local_files_only=settings.local_files_only,
            num_threads=settings.num_threads,
            query_prompt_name=settings.query_prompt_name,
            query_prompt=settings.query_prompt,
            normalize_text=settings.normalize_text,
        )
    # Wrap with priority scheduling (if enabled).
    if settings.priority_scheduling:
        inner = PriorityEmbeddingProvider(
            inner,
            index_sub_batch=settings.index_sub_batch,
        )
    # Wrap with disk cache (documents only).
    if cache_dir is not None and settings.disk_cache:
        cache = EmbeddingDiskCache(
            Path(cache_dir) / "embedding_cache.db",
            fingerprint=embedding_fingerprint(settings),
            maxsize=settings.disk_cache_size,
        )
        inner = DiskCachedEmbeddingProvider(inner, cache=cache)
    # Wrap with query LRU cache.
    if settings.cache_size > 0:
        return CachedEmbeddingProvider(inner, maxsize=settings.cache_size)
    return inner
