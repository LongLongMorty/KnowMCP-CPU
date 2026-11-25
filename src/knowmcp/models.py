from __future__ import annotations

import uuid
from datetime import datetime
from enum import StrEnum
from typing import Any

from pydantic import BaseModel, Field, computed_field

from .table_quality import quality_for_metadata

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
    # Unix times, set when the chunk is written: modified_at = the source
    # file's mtime when its current content was indexed (or the add time for
    # add_text/add_url); indexed_at = when it was written to the store.
    modified_at: float | None = None
    indexed_at: float | None = None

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
            "modified_at": self.modified_at,
            "indexed_at": self.indexed_at,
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
    # Local time with UTC offset, e.g. "2026-10-12T10:31:05+08:00" (None for
    # data indexed before timestamps existed and not yet backfilled). Lets the
    # agent prefer newer sources when documents disagree.
    modified_at: str | None = None
    indexed_at: str | None = None
    # Query-time evidence span: the sentence/row inside ``text`` that best
    # matches the query.  Offsets are relative to ``text``.
    quote: str | None = None
    quote_start: int | None = None
    quote_end: int | None = None


    @computed_field
    @property
    def citation(self) -> dict[str, Any]:
        """Structured location for citations, independent of retrieval score."""
        cit = {
            "chunk_id": self.id, "collection": self.collection,
            "source_path": self.source_path, "relative_path": self.relative_path,
            "location": {key: self.metadata[key] for key in
                         ("page", "slide", "sheet", "heading", "start_line", "end_line",
                          "table_id", "table_source", "table_index", "row_labels",
                          "col_labels", "table_bbox", "image_size", "page_size")
                         if key in self.metadata},
            "indexed_at": self.indexed_at, "modified_at": self.modified_at,
        }
        quality = self.metadata.get("table_quality")
        if not isinstance(quality, dict):
            quality = quality_for_metadata(self.metadata)
        if quality is not None:
            cit["location"]["table_quality"] = quality
        if self.quote:
            cit["quote"] = self.quote
            cit["quote_span"] = [self.quote_start, self.quote_end]
        if "precedence" in self.metadata:
            cit["precedence"] = self.metadata["precedence"]
        if "accounting_scope" in self.metadata:
            cit["accounting_scope"] = self.metadata["accounting_scope"]
        return cit


def iso_time(timestamp: float | None) -> str | None:
    """Unix time -> local ISO 8601 with offset (seconds precision)."""
    if timestamp is None:
        return None
    try:
        return datetime.fromtimestamp(float(timestamp)).astimezone().isoformat(timespec="seconds")
    except (OverflowError, OSError, ValueError):
        return None


class IndexStats(BaseModel):
    collection: str
    index_root: str | None = None
    files_scanned: int = 0
    files_indexed: int = 0
    files_skipped: int = 0
    files_deduped: int = 0
    files_removed: int = 0
    chunks_written: int = 0
    elapsed_seconds: float = 0.0
    # Wall-clock stages, independent of progress callback timing.
    phase_seconds: dict[str, float] = Field(default_factory=dict)
    errors: list[str] = Field(default_factory=list)
    low_quality_files: list[str] = Field(default_factory=list)
    failed_files: list[dict[str, Any]] = Field(default_factory=list)
    skipped_files: list[dict[str, Any]] = Field(default_factory=list)


class HealthStatus(BaseModel):
    status: str
    version: str = ""
    # True once the embedding model is loaded and search can actually run.
    # Clients should gate on this (a warmed/preloaded model may lag the top-level
    # ``status``, which only reflects the vector store).
    retrieval_ready: bool = False
    embedding: dict[str, Any] = Field(default_factory=dict)
    vectorstore: dict[str, Any] = Field(default_factory=dict)
    reranker: dict[str, Any] = Field(default_factory=dict)
    watcher: dict[str, Any] = Field(default_factory=dict)
    sync: dict[str, Any] = Field(default_factory=dict)
    ocr: dict[str, Any] = Field(default_factory=dict)
    # Effective worker/thread counts and which ones were auto-sized.
    resources: dict[str, Any] = Field(default_factory=dict)
