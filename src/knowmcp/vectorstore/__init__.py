from __future__ import annotations

from typing import TYPE_CHECKING

from ..config import QdrantSettings, Settings
from .base import SearchMode, VectorStore
from .sqlite_store import SqliteVectorStore

if TYPE_CHECKING:
    from .qdrant_store import QdrantVectorStore

__all__ = [
    "VectorStore",
    "SearchMode",
    "QdrantVectorStore",
    "SqliteVectorStore",
    "build_vector_store",
    "build_qdrant_store",
]


def __getattr__(name: str):
    # qdrant-client is optional (`pip install knowmcp[qdrant]`) and costs ~1s to
    # import, so only load it when the Qdrant backend is actually used.
    if name == "QdrantVectorStore":
        from .qdrant_store import QdrantVectorStore

        return QdrantVectorStore
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


def build_vector_store(settings: Settings) -> VectorStore:
    backend = settings.store.backend.lower()
    if backend == "sqlite":
        return SqliteVectorStore(
            settings.vector_db_path,
            keyword_search=settings.store.keyword_search,
            rrf_k=settings.store.rrf_k,
        )
    if backend == "qdrant":
        return build_qdrant_store(settings.qdrant)
    raise ValueError(f"Unknown store backend '{settings.store.backend}' (use sqlite or qdrant)")


def build_qdrant_store(settings: QdrantSettings) -> QdrantVectorStore:
    try:
        from .qdrant_store import QdrantVectorStore
    except ImportError as exc:
        raise RuntimeError(
            "STORE__BACKEND=qdrant needs qdrant-client: pip install 'knowmcp[qdrant]' "
            "(or qdrant-client>=1.10.0)"
        ) from exc
    # 优先使用 path（本地文件存储），其次 location（:memory: 或远程）
    if settings.path:
        return QdrantVectorStore(path=settings.path, timeout=settings.timeout)
    if settings.location:
        return QdrantVectorStore(location=settings.location, timeout=settings.timeout)
    return QdrantVectorStore(
        url=settings.url,
        api_key=settings.api_key,
        prefer_grpc=settings.prefer_grpc,
        timeout=settings.timeout,
    )
