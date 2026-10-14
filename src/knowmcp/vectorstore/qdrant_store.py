from __future__ import annotations

from collections.abc import Sequence
from fnmatch import fnmatch

from qdrant_client import QdrantClient
from qdrant_client import models as qm
from qdrant_client.http.exceptions import UnexpectedResponse

from ..embeddings.base import SparseVector
from ..logging import get_logger
from ..models import Chunk, ContentType, SearchFilter, SearchResult, iso_time
from .base import SearchMode, VectorStore

logger = get_logger(__name__)

DENSE_VECTOR_NAME = "dense"
SPARSE_VECTOR_NAME = "sparse"


class QdrantVectorStore(VectorStore):
    def __init__(
        self,
        *,
        url: str | None = None,
        api_key: str | None = None,
        prefer_grpc: bool = False,
        location: str | None = None,
        path: str | None = None,
        timeout: float = 30.0,
    ) -> None:
        self._indexed_collections: set[str] = set()
        # 优先使用 path（本地文件存储），其次 location（:memory: 或远程 URL）
        self._local = bool(path or location == ":memory:")
        if path:
            self._client = QdrantClient(path=path, timeout=timeout)
        elif location:
            self._client = QdrantClient(location=location, timeout=timeout)
        else:
            self._client = QdrantClient(
                url=url or "http://localhost:6333",
                api_key=api_key or None,
                prefer_grpc=prefer_grpc,
                timeout=timeout,
            )

    @property
    def client(self) -> QdrantClient:
        return self._client

    def read_context(self, collection, chunk_id, before, after) -> list[SearchResult]:
        if not self._client.collection_exists(collection):
            return []
        anchors = self._client.retrieve(collection, [chunk_id], with_payload=True)
        if not anchors:
            return []
        payload = anchors[0].payload or {}
        index = int(payload.get("chunk_index", 0))
        points, _ = self._client.scroll(
            collection_name=collection,
            scroll_filter=qm.Filter(must=[
                qm.FieldCondition(key="source_path", match=qm.MatchValue(value=payload["source_path"])),
                qm.FieldCondition(key="file_hash", match=qm.MatchValue(value=payload["file_hash"])),
                qm.FieldCondition(key="chunk_index", range=qm.Range(gte=index-before, lte=index+after)),
            ]),
            limit=before + after + 1, with_payload=True, with_vectors=False,
        )
        points.sort(key=lambda p: int((p.payload or {}).get("chunk_index", 0)))
        return [self._to_result(collection, p, "context") for p in points]

    def ensure_collection(
        self,
        name: str,
        *,
        dense_dim: int,
        sparse: bool = False,
        recreate: bool = False,
    ) -> None:
        exists = self._client.collection_exists(name)
        if exists and recreate:
            self._client.delete_collection(name)
            self._indexed_collections.discard(name)
            exists = False
        if not exists:
            vectors_config = {
                DENSE_VECTOR_NAME: qm.VectorParams(
                    size=dense_dim, distance=qm.Distance.COSINE
                )
            }
            sparse_vectors_config = None
            if sparse:
                sparse_vectors_config = {
                    SPARSE_VECTOR_NAME: qm.SparseVectorParams(
                        index=qm.SparseIndexParams(on_disk=False)
                    )
                }
            self._client.create_collection(
                collection_name=name,
                vectors_config=vectors_config,
                sparse_vectors_config=sparse_vectors_config,
            )
            logger.info(
                "Created collection '%s' (dense_dim=%d, sparse=%s)",
                name,
                dense_dim,
                sparse,
            )
        self._ensure_payload_indexes(name)

    def _ensure_payload_indexes(self, name: str) -> None:
        if name in self._indexed_collections:
            return
        if self._local:
            self._indexed_collections.add(name)
            return
        for field in (
            "content_type",
            "source_path",
            "metadata.lang",
            "metadata.kind",
            "metadata.symbol",
        ):
            try:
                self._client.create_payload_index(
                    collection_name=name,
                    field_name=field,
                    field_schema=qm.PayloadSchemaType.KEYWORD,
                    wait=True,
                )
            except Exception as exc:  # noqa: BLE001
                logger.debug("Payload index '%s' not created: %s", field, exc)
        self._indexed_collections.add(name)

    def list_collections(self) -> list[str]:
        return [c.name for c in self._client.get_collections().collections]

    def delete_collection(self, name: str) -> None:
        self._client.delete_collection(name)
        logger.info("Deleted collection '%s'", name)

    def upsert(
        self,
        chunks: Sequence[Chunk],
        dense_vectors: Sequence[Sequence[float]],
        sparse_vectors: Sequence[SparseVector] | None = None,
    ) -> int:
        if not chunks:
            return 0
        points: list[qm.PointStruct] = []
        for position, chunk in enumerate(chunks):
            vector: dict = {DENSE_VECTOR_NAME: list(dense_vectors[position])}
            if sparse_vectors is not None and position < len(sparse_vectors):
                sparse = sparse_vectors[position]
                if sparse.indices:
                    vector[SPARSE_VECTOR_NAME] = qm.SparseVector(
                        indices=sparse.indices, values=sparse.values
                    )
            points.append(
                qm.PointStruct(id=chunk.id, vector=vector, payload=chunk.to_payload())
            )
        self._client.upsert(
            collection_name=chunks[0].collection, points=points, wait=True
        )
        return len(points)

    def delete_by_source(self, collection: str, source_path: str) -> None:
        self._client.delete(
            collection_name=collection,
            points_selector=qm.FilterSelector(
                filter=qm.Filter(
                    must=[
                        qm.FieldCondition(
                            key="source_path", match=qm.MatchValue(value=source_path)
                        )
                    ]
                )
            ),
            wait=True,
        )

    def delete_stale_by_source(
        self, collection: str, source_path: str, keep_hash: str
    ) -> None:
        self._client.delete(
            collection_name=collection,
            points_selector=qm.FilterSelector(
                filter=qm.Filter(
                    must=[
                        qm.FieldCondition(
                            key="source_path", match=qm.MatchValue(value=source_path)
                        )
                    ],
                    must_not=[
                        qm.FieldCondition(
                            key="file_hash", match=qm.MatchValue(value=keep_hash)
                        )
                    ],
                )
            ),
            wait=True,
        )

    def count(self, collection: str) -> int:
        return int(self._client.count(collection_name=collection, exact=True).count)

    def _build_filter(self, search_filter: SearchFilter | None) -> qm.Filter | None:
        if search_filter is None or search_filter.is_empty():
            return None
        must: list[qm.Condition] = []
        must_not: list[qm.Condition] = []
        if search_filter.content_types:
            must.append(
                qm.FieldCondition(
                    key="content_type",
                    match=qm.MatchAny(
                        any=[ct.value for ct in search_filter.content_types]
                    ),
                )
            )
        if search_filter.sources:
            must.append(
                qm.FieldCondition(
                    key="source_path", match=qm.MatchAny(any=list(search_filter.sources))
                )
            )
        if search_filter.exclude_sources:
            must_not.append(
                qm.FieldCondition(
                    key="source_path",
                    match=qm.MatchAny(any=list(search_filter.exclude_sources)),
                )
            )
        for key, value in (search_filter.metadata or {}).items():
            must.append(
                qm.FieldCondition(
                    key=f"metadata.{key}", match=qm.MatchValue(value=value)
                )
            )
        for key, value in (search_filter.metadata_exclude or {}).items():
            must_not.append(
                qm.FieldCondition(
                    key=f"metadata.{key}", match=qm.MatchValue(value=value)
                )
            )
        if not must and not must_not:
            return None
        return qm.Filter(must=must or None, must_not=must_not or None)

    @staticmethod
    def _passes_client_filters(
        result: SearchResult, search_filter: SearchFilter | None
    ) -> bool:
        if search_filter is None:
            return True
        path = result.relative_path
        if search_filter.path_prefix and not path.startswith(search_filter.path_prefix):
            return False
        if search_filter.path_glob and not fnmatch(path, search_filter.path_glob):
            return False
        if search_filter.exclude_path_glob and fnmatch(
            path, search_filter.exclude_path_glob
        ):
            return False
        return True

    def search(
        self,
        collection: str,
        *,
        query_dense: Sequence[float] | None,
        query_sparse: SparseVector | None,
        limit: int,
        mode: SearchMode = SearchMode.HYBRID,
        search_filter: SearchFilter | None = None,
        query_text: str | None = None,
    ) -> list[SearchResult]:
        query_filter = self._build_filter(search_filter)
        needs_client_filter = bool(
            search_filter and search_filter.has_client_side
        )
        fetch_limit = limit * 4 if needs_client_filter else limit
        prefetch_limit = max(fetch_limit, limit) * 4

        has_sparse = query_sparse is not None and bool(query_sparse.indices)

        response = None
        if mode is SearchMode.HYBRID and has_sparse:
            prefetch = [
                qm.Prefetch(
                    query=list(query_dense) if query_dense is not None else None,
                    using=DENSE_VECTOR_NAME,
                    limit=prefetch_limit,
                ),
                qm.Prefetch(
                    query=qm.SparseVector(
                        indices=query_sparse.indices, values=query_sparse.values
                    ),
                    using=SPARSE_VECTOR_NAME,
                    limit=prefetch_limit,
                ),
            ]
            try:
                response = self._client.query_points(
                    collection_name=collection,
                    prefetch=prefetch,
                    query=qm.FusionQuery(fusion=qm.Fusion.RRF),
                    limit=fetch_limit,
                    query_filter=query_filter,
                    with_payload=True,
                )
                matched_by = "hybrid"
            except Exception as exc:  # noqa: BLE001
                logger.warning(
                    "Hybrid search unavailable for '%s' (%s); falling back to dense",
                    collection,
                    exc,
                )
                response = None
        elif mode is SearchMode.SPARSE and has_sparse:
            try:
                response = self._client.query_points(
                    collection_name=collection,
                    query=qm.SparseVector(
                        indices=query_sparse.indices, values=query_sparse.values
                    ),
                    using=SPARSE_VECTOR_NAME,
                    limit=fetch_limit,
                    query_filter=query_filter,
                    with_payload=True,
                )
                matched_by = "sparse"
            except Exception as exc:  # noqa: BLE001
                logger.warning(
                    "Sparse search unavailable for '%s' (%s); falling back to dense",
                    collection,
                    exc,
                )
                response = None

        if response is None:
            response = self._client.query_points(
                collection_name=collection,
                query=list(query_dense) if query_dense is not None else None,
                using=DENSE_VECTOR_NAME,
                limit=fetch_limit,
                query_filter=query_filter,
                with_payload=True,
            )
            matched_by = "dense"

        results = [
            self._to_result(collection, point, matched_by) for point in response.points
        ]
        if needs_client_filter:
            results = [
                r for r in results if self._passes_client_filters(r, search_filter)
            ]
        return results[:limit]

    @staticmethod
    def _to_result(collection: str, point, matched_by: str) -> SearchResult:
        payload = point.payload or {}
        return SearchResult(
            id=str(point.id),
            score=float(getattr(point, "score", 0.0)),
            text=payload.get("text", ""),
            collection=payload.get("collection", collection),
            source_path=payload.get("source_path", ""),
            relative_path=payload.get("relative_path", ""),
            content_type=ContentType(payload.get("content_type", ContentType.TEXT.value)),
            chunk_index=int(payload.get("chunk_index", 0)),
            metadata=payload.get("metadata", {}) or {},
            matched_by=matched_by,
            modified_at=iso_time(payload.get("modified_at")),
            indexed_at=iso_time(payload.get("indexed_at")),
        )

    def health(self) -> dict:
        try:
            collections = self.list_collections()
            return {"backend": "qdrant", "status": "ok", "collections": collections}
        except (UnexpectedResponse, Exception) as exc:  # noqa: BLE001
            return {"backend": "qdrant", "status": "error", "detail": str(exc)}

    def close(self) -> None:
        try:
            self._client.close()
        except Exception:  # noqa: BLE001
            logger.debug("Failed to close Qdrant client", exc_info=True)
