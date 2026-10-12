from __future__ import annotations

import uuid
from enum import StrEnum
from typing import Any

from pydantic import BaseModel, Field

_ID_NAMESPACE = uuid.UUID("7c9d3f4a-1b2e-4d6f-9a8b-0c1d2e3f4a5b")


class ContentType(StrEnum):
    MARKDOWN = "markdown"
    TEXT = "text"
    CODE = "code"
    DOCUMENT = "document"
    WEB = "web"
    IMAGE = "image"
    SPREADSHEET = "spreadsheet"


class Chunk(BaseModel):
    id: str
    text: str
    collection: str
    source_path: str
    relative_path: str
    content_type: ContentType
    chunk_index: int
    file_hash: str
    metadata: dict[str, Any] = Field(default_factory=dict)

    @staticmethod
    def make_id(
        collection: str, source_path: str, file_hash: str, chunk_index: int
    ) -> str:
        key = f"{collection}:{source_path}:{file_hash}:{chunk_index}"
        return str(uuid.uuid5(_ID_NAMESPACE, key))

    def to_payload(self) -> dict[str, Any]:
        return {
            "text": self.text,
            "collection": self.collection,
            "source_path": self.source_path,
            "relative_path": self.relative_path,
            "content_type": self.content_type.value,
            "chunk_index": self.chunk_index,
            "file_hash": self.file_hash,
            "metadata": self.metadata,
        }


class SearchFilter(BaseModel):
    """Structured retrieval filter.

    Server-side conditions (content type, sources, metadata) are pushed down to
    the vector store; path globs and exclusions are applied on the client after
    retrieval.
    """

    content_types: list[ContentType] | None = None
    sources: list[str] | None = None
    exclude_sources: list[str] | None = None
    metadata: dict[str, str] | None = None
    metadata_exclude: dict[str, str] | None = None
    path_prefix: str | None = None
    path_glob: str | None = None
    exclude_path_glob: str | None = None

    def is_empty(self) -> bool:
        return not any(
            (
                self.content_types,
                self.sources,
                self.exclude_sources,
                self.metadata,
                self.metadata_exclude,
                self.path_prefix,
                self.path_glob,
                self.exclude_path_glob,
            )
        )

    @property
    def has_client_side(self) -> bool:
        return bool(self.path_prefix or self.path_glob or self.exclude_path_glob)


class SearchResult(BaseModel):
    id: str
    score: float
    text: str
    collection: str
    source_path: str
    relative_path: str
    content_type: ContentType
    chunk_index: int
    metadata: dict[str, Any] = Field(default_factory=dict)
    matched_by: str = "dense"
    rerank_score: float | None = None
    # Set when ``text`` was clipped by the response character budget.
    truncated: bool = False


class IndexStats(BaseModel):
    collection: str
    files_scanned: int = 0
    files_indexed: int = 0
    files_skipped: int = 0
    files_deduped: int = 0
    files_removed: int = 0
    chunks_written: int = 0
    elapsed_seconds: float = 0.0
    errors: list[str] = Field(default_factory=list)
    low_quality_files: list[str] = Field(default_factory=list)


class HealthStatus(BaseModel):
    status: str
    version: str = ""
    embedding: dict[str, Any] = Field(default_factory=dict)
    vectorstore: dict[str, Any] = Field(default_factory=dict)
    reranker: dict[str, Any] = Field(default_factory=dict)
    watcher: dict[str, Any] = Field(default_factory=dict)
    ocr: dict[str, Any] = Field(default_factory=dict)
