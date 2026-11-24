from __future__ import annotations

import hashlib
import os
import threading
import time
import uuid
from collections.abc import Callable, Iterator, Sequence
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass
from fnmatch import fnmatch
from pathlib import Path

from ..chunking import ChunkSplitter
from ..config import Settings
from ..embeddings.base import EmbeddingProvider
from ..hardware import resolve_resources
from ..logging import get_logger
from ..models import Chunk, ContentType, IndexStats
from ..ocr import build_ocr
from ..ocr.cache import CachingOcrEngine
from ..parsers import ParserRegistry
from ..parsers.base import Parser, TextBlock
from ..parsers.html import HtmlParser
from ..quality import assess_text
from ..reports import infer_report, report_id
from ..services.web import WebFetcher
from ..table_quality import quality_for_metadata
from ..vectorstore.base import VectorStore
from .cpu_priority import indexing_priority
from .memory_guard import check_memory
from .precedence import accounting_scope, extract_precedence_cues
from .state import IndexState

logger = get_logger(__name__)

_MATCH_ALL = {"**/*", "**", "*"}

# Unsupported files listed one by one in a result; the rest are only counted.
MAX_UNSUPPORTED_LISTED = 200
# Probe name used to test whether an exclude pattern covers a whole directory.
_DIR_PROBE = "__knowmcp_probe__"


class ScanLimitError(Exception):
    """A folder is too large (or too broad) to index safely in one run."""

    def __init__(self, code: str, message: str, hint: str) -> None:
        super().__init__(message)
        self.code = code
        self.hint = hint


def _stamp(chunks: list[Chunk], *, modified_at: float) -> None:
    indexed_at = time.time()
    for chunk in chunks:
        chunk.modified_at = modified_at
        chunk.indexed_at = indexed_at

def _inject_parent_key(metadata: dict) -> None:
    """Tag a chunk with the structural unit it belongs to.

    ``parent_kind`` is table / page / slide / sheet / section; ``parent_key``
    identifies the unit within one file version (the store scopes lookups by
    source path and file hash, so the key holds only the structural part).
    New table blocks use ``table_id`` directly as the key; PDF table IDs keep
    the ``page:N:table:M`` shape so page parents still include their tables.
    Chunks with no recognisable structure get no key and fall back to the
    fixed neighbour window.
    """
    kind = metadata.get("kind")
    page = metadata.get("page")
    if kind == "table":
        table_id = metadata.get("table_id")
        if table_id:
            metadata["parent_kind"] = "table"
            metadata["parent_key"] = str(table_id)
            return
    if kind == "pdf_table" and page is not None:
        table_id = metadata.get("table_id") or (
            f"page:{page}:table:{metadata.get('table_index', 0)}"
        )
        metadata["table_id"] = table_id
        metadata["parent_kind"] = "table"
        metadata["parent_key"] = table_id
        return
    if kind == "page" and page is not None:
        metadata["parent_kind"] = "page"
        metadata["parent_key"] = f"page:{page}"
        return
    if kind == "slide" and metadata.get("slide") is not None:
        metadata["parent_kind"] = "slide"
        metadata["parent_key"] = f"slide:{metadata['slide']}"
        return
    if kind == "sheet" and metadata.get("sheet") is not None:
        metadata["parent_kind"] = "sheet"
        metadata["parent_key"] = f"sheet:{metadata['sheet']}"
        return
    breadcrumb = metadata.get("breadcrumb")
    section_path = metadata.get("section_path")
    if section_path:
        path = section_path
    elif breadcrumb:
        path = " > ".join(str(part) for part in breadcrumb)
    elif metadata.get("heading"):
        path = str(metadata["heading"])
    else:
        return
    metadata["section_path"] = path
    metadata["parent_kind"] = "section"
    metadata["parent_key"] = f"section:{path}"


# Progress reporter: (processed, total, phase) — phase is "parse" or "embed".
ProgressReporter = Callable[[int, int, str], None]


@dataclass(slots=True)
class _Candidate:
    file_path: Path
    parser: Parser
    file_hash: str
    size: int
    mtime: float


@dataclass(slots=True)
class _FileWork:
    source_path: str
    relative_path: str
    content_type: ContentType
    file_hash: str
    size: int
    mtime: float
    chunks: list[Chunk]
    low_quality: bool = False
    truncated: bool = False
    report: dict | None = None


class IndexPipeline:
    def __init__(
        self,
        settings: Settings,
        embedding: EmbeddingProvider,
        store: VectorStore,
        state: IndexState,
        registry: ParserRegistry | None = None,
        splitter: ChunkSplitter | None = None,
        fetcher: WebFetcher | None = None,
    ) -> None:
        # Fill auto (0) worker/OCR-thread settings before OCR and the parser
        # pool read them; a no-op when App already resolved them.
        resolve_resources(settings)
        self._settings = settings
        self._embedding = embedding
        self._store = store
        self._state = state
        # Serialize mutations per collection: the MCP tool, the Web task queue
        # and the file watcher can otherwise index the same collection at once.
        self._locks: dict[str, threading.Lock] = {}
        self._locks_guard = threading.Lock()
        ocr = build_ocr(settings.ocr)
        if ocr is not None and settings.ocr.cache_enabled and settings.ocr.cache_size > 0:
            ocr = CachingOcrEngine(
                ocr,
                db_path=settings.data_dir / "ocr_cache.db",
                maxsize=settings.ocr.cache_size,
            )
        self._ocr = ocr
        self._registry = registry or ParserRegistry(
            ocr=self._ocr,
            ocr_min_chars=settings.ocr.min_text_chars,
            pdf_dpi=settings.ocr.pdf_dpi,
            embedded_images=settings.ocr.embedded_images,
            embedded_images_min_page_chars=settings.ocr.embedded_images_min_page_chars,
            min_image_pixels=settings.ocr.min_image_pixels,
            max_image_pixels=settings.ocr.max_image_pixels,
            max_image_aspect_ratio=settings.ocr.max_image_aspect_ratio,
            ocr_min_confidence=settings.ocr.min_confidence,
            ocr_layout_rows=settings.ocr.layout_rows,
            ocr_garbled_page=settings.ocr.garbled_page_ocr,
            spreadsheet_rows_per_block=settings.indexing.spreadsheet_rows_per_block,
            spreadsheet_max_blocks=settings.indexing.max_chunks_per_file,
            office_enabled=settings.office.enabled,
            office_soffice=settings.office.soffice_path,
            office_timeout=settings.office.timeout,
            html_to_markdown=settings.parsers.html_to_markdown,
            inherit_table_context=settings.parsers.inherit_table_context,
            pdf_dedup_tables=settings.parsers.pdf_dedup_tables,
            pdf_table_lead_chars=settings.parsers.pdf_table_lead_chars,
        )
        self._splitter = splitter or ChunkSplitter(
            chunk_size=settings.indexing.chunk_size,
            chunk_overlap=settings.indexing.chunk_overlap,
            table_context_header=settings.indexing.table_context_header,
        )
        self._fetcher = fetcher
        self._html_parser = HtmlParser()
        # Optional subprocess parse isolation (timeout + crash containment). Only
        # when using the default registry (an injected registry isn't picklable).
        self._parser_pool = None
        if registry is None and settings.indexing.parse_in_subprocess:
            self._parser_pool = self._build_parser_pool(settings)

    @staticmethod
    def _build_parser_pool(settings: Settings):
        from .parser_pool import ParserPool

        cfg = {
            "ocr": settings.ocr.model_dump(),
            "ocr_cache": settings.ocr.cache_size if settings.ocr.cache_enabled else 0,
            "ocr_num_threads": settings.ocr.num_threads,
            "data_dir": str(settings.data_dir),
            "low_priority": settings.indexing.low_priority,
            "parsers": {
                "ocr_min_chars": settings.ocr.min_text_chars,
                "pdf_dpi": settings.ocr.pdf_dpi,
                "embedded_images": settings.ocr.embedded_images,
                "embedded_images_min_page_chars": settings.ocr.embedded_images_min_page_chars,
                "min_image_pixels": settings.ocr.min_image_pixels,
                "max_image_pixels": settings.ocr.max_image_pixels,
                "max_image_aspect_ratio": settings.ocr.max_image_aspect_ratio,
                "ocr_min_confidence": settings.ocr.min_confidence,
                "ocr_layout_rows": settings.ocr.layout_rows,
                "ocr_garbled_page": settings.ocr.garbled_page_ocr,
                "spreadsheet_rows_per_block": settings.indexing.spreadsheet_rows_per_block,
                "spreadsheet_max_blocks": settings.indexing.max_chunks_per_file,
                "office_enabled": settings.office.enabled,
                "office_soffice": settings.office.soffice_path,
                "office_timeout": settings.office.timeout,
                "html_to_markdown": settings.parsers.html_to_markdown,
                "pdf_dedup_tables": settings.parsers.pdf_dedup_tables,
                "pdf_table_lead_chars": settings.parsers.pdf_table_lead_chars,
            },
        }
        return ParserPool(
            cfg,
            workers=settings.indexing.max_workers,
            max_tasks_per_child=settings.indexing.parse_max_tasks_per_child,
        )

    @property
    def state(self) -> IndexState:
        return self._state

    @property
    def ocr(self):
        return self._ocr

    @property
    def registry(self) -> ParserRegistry:
        return self._registry

    def close(self) -> None:
        if self._parser_pool is not None:
            self._parser_pool.close()
        close = getattr(self._ocr, "close", None)
        if callable(close):
            close()

    def _collection_lock(self, collection: str) -> threading.Lock:
        with self._locks_guard:
            lock = self._locks.get(collection)
            if lock is None:
                lock = threading.Lock()
                self._locks[collection] = lock
            return lock

    def _check_allowed(self, path: Path) -> None:
        roots = [
            Path(root).expanduser().resolve()
            for root in self._settings.indexing.allowed_roots
        ]
        if not roots:
            return
        target = path.expanduser().resolve()
        if not any(target == root or root in target.parents for root in roots):
            raise ValueError(
                f"path not allowed by KNOWMCP_INDEXING__ALLOWED_ROOTS: {target}"
            )

    def ensure_collection(self, collection: str, *, recreate: bool = False) -> None:
        self._store.ensure_collection(
            collection,
            dense_dim=self._embedding.dimension,
            sparse=self._embedding.supports_sparse,
            recreate=recreate,
        )

    def index_path(
        self,
        collection: str,
        path: str | Path,
        *,
        include: Sequence[str] | None = None,
        exclude: Sequence[str] | None = None,
        content_types: Sequence[ContentType] | None = None,
        force: bool = False,
        base: str | Path | None = None,
        progress: ProgressReporter | None = None,
        _recovery_id: str | None = None,
        _keep_synced: bool | None = None,
    ) -> IndexStats:
        with self._collection_lock(collection), indexing_priority(
            self._settings.indexing.low_priority
        ):
            target = Path(path).expanduser().resolve()
            self._check_allowed(target)
            durable = self._settings.store.backend.lower() == "sqlite"
            operation_id = _recovery_id
            if durable and operation_id is None:
                operation_id = uuid.uuid4().hex
                self._state.begin_recovery(
                    operation_id, collection, str(target), is_directory=target.is_dir(),
                    include=list(include) if include is not None else None,
                    exclude=list(exclude) if exclude is not None else None,
                    content_types=[ct.value for ct in content_types] if content_types is not None else None,
                    force=force, keep_synced=_keep_synced,
                    base_path=str(Path(base).expanduser().resolve()) if base is not None else None,
                )
            if _recovery_id is not None and not any(
                item["id"] == _recovery_id for item in self._state.list_recoveries(collection)
            ):
                raise ValueError("Recovery operation was cancelled")
            try:
                stats = self._index_path(
                    collection, target, include=include, exclude=exclude,
                    content_types=content_types, force=force, base=base, progress=progress,
                )
                if operation_id is not None:
                    if stats.errors or stats.failed_files:
                        self._state.fail_recovery(operation_id, "; ".join(stats.errors) or "Indexing failed")
                    else:
                        if _keep_synced and target.is_dir():
                            self._state.register_source(
                                collection, str(target), include=list(include) if include else None,
                                exclude=list(exclude) if exclude else None,
                                content_types=[ct.value for ct in content_types] if content_types else None,
                            )
                        self._state.complete_recovery(operation_id)
                return stats
            except Exception as exc:
                if operation_id is not None:
                    self._state.fail_recovery(operation_id, str(exc))
                raise

    def _index_path(
        self,
        collection: str,
        path: str | Path,
        *,
        include: Sequence[str] | None = None,
        exclude: Sequence[str] | None = None,
        content_types: Sequence[ContentType] | None = None,
        force: bool = False,
        base: str | Path | None = None,
        progress: ProgressReporter | None = None,
    ) -> IndexStats:
        started = time.perf_counter()
        scan_root = Path(path).expanduser().resolve()
        self._check_allowed(scan_root)
        if base is not None:
            base_root = Path(base).expanduser().resolve()
        elif scan_root.is_dir():
            base_root = scan_root
        else:
            base_root = scan_root.parent
        stats = IndexStats(collection=collection, index_root=str(base_root))
        if not scan_root.exists():
            stats.errors.append(f"path does not exist: {scan_root}")
            stats.failed_files.append(self._file_issue(scan_root, "source_missing", "来源不存在", "恢复文件路径后重试"))
            stats.elapsed_seconds = time.perf_counter() - started
            return stats

        self.ensure_collection(collection)
        include_patterns = list(include) if include else list(self._settings.indexing.include)
        exclude_patterns = list(exclude) if exclude else list(self._settings.indexing.exclude)
        allowed_types = set(content_types) if content_types else None

        unsupported: list[tuple[Path, str]] = []
        try:
            files = self._discover(
                scan_root, base_root, include_patterns, exclude_patterns, unsupported
            )
        except ScanLimitError as exc:
            logger.warning("Refusing to index %s: %s", scan_root, exc)
            stats.errors.append(f"{scan_root}: {exc}")
            stats.failed_files.append(
                self._file_issue(scan_root, exc.code, str(exc), exc.hint, retryable=False)
            )
            stats.elapsed_seconds = round(time.perf_counter() - started, 3)
            return stats
        self._report_unsupported(stats, scan_root, unsupported)
        discovered = {str(file_path) for file_path in files}
        scan_hashes: dict[str, str] = {}
        candidates: list[_Candidate] = []
        deduped_paths: list[str] = []
        seen: set[str] = set()
        for file_path in files:
            stats.files_scanned += 1
            try:
                candidate, reason = self._prepare_file(
                    collection, file_path, allowed_types, force, discovered, scan_hashes
                )
            except Exception as exc:  # noqa: BLE001
                logger.exception("Failed to prepare %s", file_path)
                stats.errors.append(f"{file_path}: {exc}")
                stats.failed_files.append(self._file_issue(file_path, "read_failed", str(exc), "检查文件权限后重试"))
                continue
            seen.add(str(file_path))
            if candidate is None:
                if reason == "dedup":
                    stats.files_deduped += 1
                    deduped_paths.append(str(file_path))
                else:
                    stats.files_skipped += 1
                    if reason == "too_large":
                        stats.skipped_files.append(self._file_issue(file_path, "file_too_large", "文件超过大小上限", "调整大小上限或拆分文件后重试", retryable=False))
            else:
                candidates.append(candidate)

        if unsupported and not files and not stats.failed_files:
            # Everything found was an unsupported format: say so, don't "succeed".
            stats.errors.append(
                f"{scan_root}: 未找到可导入的文件（{len(unsupported)} 个文件格式不受支持）"
            )

        parse_started = time.perf_counter()
        stats.phase_seconds["scan"] = round(parse_started - started, 3)

        # Parse + embed in bounded windows so peak RAM tracks the window, not the
        # whole folder. Within a window the two stages still run sequentially
        # (parse then embed): overlapping them was measured slower (133s -> 147s
        # on data/corpus), since OCR and the embedding model each already use
        # every core. Progress "parse" is cumulative (files/total files);
        # "ocr"/"embed" progress is per window.
        total_files = len(candidates)
        parsed_before = 0
        parse_seconds = 0.0
        store_seconds = 0.0
        low_quality: list[str] = []

        def on_parse(done: int, _total: int, _phase: str) -> None:
            if progress is not None:
                progress(parsed_before + done, total_files, "parse")

        windows = list(self._candidate_windows(candidates))
        for index, window in enumerate(windows):
            try:
                check_memory(
                    self._settings.indexing.memory_threshold_percent,
                    context=f"Before parsing window of {len(window)} file(s)",
                )
            except MemoryError as exc:
                # A window boundary is a safe stop point: earlier windows are
                # already committed, so report the remainder as retryable instead
                # of failing the whole run (the task layer turns this into
                # partial_success when any window succeeded).
                deferred = [
                    candidate for remaining in windows[index:] for candidate in remaining
                ]
                for candidate in deferred:
                    stats.failed_files.append(
                        self._file_issue(
                            candidate.file_path, "memory_low", "内存不足，本次未处理",
                            "释放内存，或降低 KNOWMCP_INDEXING__MAX_WORKERS / 关闭 OCR 后重试",
                        )
                    )
                stats.errors.append(f"内存不足，已停止本次索引：{exc}")
                logger.warning("Stopping index for '%s' early: %s", collection, exc)
                break
            window_started = time.perf_counter()
            works, errors = self._build_works(
                collection, base_root, window, on_parse if progress is not None else None
            )
            self._reocr_low_quality(collection, base_root, works, progress)
            parse_seconds += time.perf_counter() - window_started
            parsed_before += len(window)

            stats.errors.extend(errors)
            for candidate in window:
                prefix = str(candidate.file_path) + ": "
                for error in errors:
                    if error.startswith(prefix):
                        stats.failed_files.append(self._file_issue(candidate.file_path, "parse_failed", error[len(prefix):], "检查文件格式或解析超时设置后重试"))
            for work in works:
                if not work.chunks:
                    stats.errors.append(f"{work.source_path}: no extracted text")
                    stats.failed_files.append(self._file_issue(Path(work.source_path), "no_text", "未提取到可检索文字", "扫描件请启用 OCR，其他文件请检查内容后重试"))
            live = [work for work in works if work.chunks]
            stats.files_indexed += len(live)
            low_quality.extend(work.relative_path for work in live if work.low_quality)

            store_started = time.perf_counter()
            stats.chunks_written += self._store_works(collection, live, progress)
            store_seconds += time.perf_counter() - store_started

        if not candidates and progress is not None:
            progress(0, 0, "parse")
            progress(0, 0, "embed")

        stats.phase_seconds["parse_chunk"] = round(parse_seconds, 3)
        stats.phase_seconds["embed_store"] = round(store_seconds, 3)
        stats.low_quality_files = sorted(low_quality)
        if stats.low_quality_files:
            logger.warning(
                "Low-quality text extraction in %d file(s): %s. Scanned/CNKI PDFs "
                "may need OCR (set KNOWMCP_OCR__ENABLED=true).",
                len(stats.low_quality_files),
                ", ".join(stats.low_quality_files),
            )
        # Drop any vectors/manifest left for files that were deduped this run
        # (they may have been indexed before the duplicate appeared).
        for path in deduped_paths:
            self._store.delete_by_source(collection, path)
            self._state.remove(collection, path)
        # Prune only when scanning a directory: indexing a single file must not
        # remove its siblings (e.g. UI uploads one file at a time, and the file
        # watcher reindexes single files).
        stats.files_removed = (
            self._prune(collection, base_root, seen) if scan_root.is_dir() else 0
        )
        stats.elapsed_seconds = round(time.perf_counter() - started, 3)
        logger.info(
            "index_path collection=%s root=%s scanned=%d indexed=%d skipped=%d removed=%d chunks=%d workers=%d",
            collection,
            scan_root,
            stats.files_scanned,
            stats.files_indexed,
            stats.files_skipped,
            stats.files_removed,
            stats.chunks_written,
            self._settings.indexing.max_workers,
        )
        return stats

    def add_text(
        self,
        collection: str,
        text: str,
        *,
        source: str,
        metadata: dict | None = None,
        content_type: ContentType = ContentType.TEXT,
        file_hash: str | None = None,
    ) -> int:
        computed_hash = file_hash or hashlib.sha256(text.encode("utf-8")).hexdigest()
        block = TextBlock(text=text, metadata=dict(metadata or {}))
        with self._collection_lock(collection):
            self.ensure_collection(collection)
            return self._write_blocks(
                collection,
                source_path=source,
                relative_path=source,
                content_type=content_type,
                blocks=[block],
                file_hash=computed_hash,
                size=len(text),
            )

    def add_url(
        self,
        collection: str,
        url: str,
        *,
        metadata: dict | None = None,
    ) -> int:
        fetcher = self._fetcher or WebFetcher(self._settings.web)
        page = fetcher.fetch(url)
        blocks = self._html_parser.parse_string(page.html, source=page.url)
        if metadata:
            for block in blocks:
                block.metadata.update(metadata)
        file_hash = hashlib.sha256(page.html.encode("utf-8")).hexdigest()
        with self._collection_lock(collection):
            self.ensure_collection(collection)
            return self._write_blocks(
                collection,
                source_path=page.url,
                relative_path=page.url,
                content_type=ContentType.WEB,
                blocks=blocks,
                file_hash=file_hash,
                size=len(page.html),
            )

    def delete_document(self, collection: str, source: str) -> None:
        with self._collection_lock(collection):
            self._state.cancel_recoveries_for_source(collection, source)
            self._store.delete_by_source(collection, source)
            self._state.remove(collection, source)

    def delete_collection(self, collection: str) -> None:
        with self._collection_lock(collection):
            self._state.delete_collection_info(collection)
            self._store.delete_collection(collection)
            for source in list(self._state.sources(collection)):
                self._state.remove(collection, source)
            # Otherwise the next reconcile would silently re-create it.
            self._state.unregister_source(collection)
            self._state.clear_reports(collection)

    def refresh_reports(self, collection: str, *, allowed_roots: list[Path] | None = None) -> dict:
        """Explicit metadata-only backfill for indexed PDFs; never re-embed.

        Read only unchanged, already-indexed files. HTTP callers additionally
        supply their restricted roots, matching the REST indexing boundary.
        """
        import pymupdf

        scanned = updated = 0
        errors = []
        with self._collection_lock(collection):
            for source in list(self._state.sources(collection)):
                path = Path(source)
                if path.suffix.lower() != ".pdf":
                    continue
                scanned += 1
                try:
                    self._check_allowed(path)
                    resolved = path.resolve()
                    if allowed_roots is not None and not any(
                        resolved == root or root in resolved.parents for root in allowed_roots
                    ):
                        raise ValueError("Source outside HTTP allowed roots; use MCP refresh_reports")
                    with path.open("rb") as stream:
                        file_hash = hashlib.file_digest(stream, "sha256").hexdigest()
                    if file_hash != self._state.get_hash(collection, source):
                        raise ValueError("Source changed since indexing; re-index before refreshing metadata")
                    with pymupdf.open(path) as document:
                        blocks = [TextBlock(text=document[i].get_text(), metadata={"page": i + 1})
                                  for i in range(min(3, len(document)))]
                    inferred = infer_report(blocks)
                    if inferred is None:
                        raise ValueError("No unambiguous report type on PDF cover; existing metadata preserved")
                    self._state.save_report(collection, report_id(collection, source), source,
                                            file_hash, inferred)
                    updated += inferred is not None
                except Exception as exc:  # noqa: BLE001
                    errors.append({"source_path": source, "error": str(exc)})
        return {"collection": collection, "files_scanned": scanned, "reports_updated": updated,
                "errors": errors, "embeddings_changed": False}

    def heal_missing(self, collection: str, root: str | Path) -> int:
        """Forget manifest entries under *root* whose vectors are missing or
        incomplete in the store, so the next incremental index re-embeds them
        instead of skipping them as "unchanged" (e.g. after a crash or vectors
        deleted by hand). Returns how many were reset.

        Deliberately does nothing when the store holds *no* vectors at all for
        the collection: that is a wholesale loss (deleted ``vectors.db``, an
        unmigrated backend, ...) and silently re-embedding the whole corpus on
        startup can be huge. The user is pointed at the migration script /
        ``force=true`` instead.
        """
        root_str = str(Path(root).expanduser().resolve()).rstrip("\\/")
        prefix = root_str + os.sep
        reset = 0
        with self._collection_lock(collection):
            versions = self._store.source_versions(collection)
            counts = self._store.source_counts(collection) if versions is None else {
                source: sum(hashes.values()) for source, hashes in versions.items()
            }
            if counts is None:
                return 0
            if not counts:
                logger.warning(
                    "Collection '%s' has manifest entries under %s but no vectors in the "
                    "store; skipping auto-heal to avoid a silent full re-index. Run "
                    "scripts/migrate_qdrant_to_sqlite.py or re-index with force=true if this "
                    "is expected.",
                    collection,
                    root_str,
                )
                return 0
            entries = self._state.entries_with_hash(collection)
            known = {source for source, _, _ in entries}
            for source in counts.keys() - known:
                if source == root_str or source.startswith(prefix):
                    logger.warning("Collection '%s': source has vectors but no manifest: %s", collection, source)
            for source, file_hash, chunk_count in entries:
                if source != root_str and not source.startswith(prefix):
                    continue
                expected_versions = {file_hash: chunk_count} if chunk_count else {}
                mismatch = (versions.get(source, {}) != expected_versions if versions is not None
                            else counts.get(source, 0) != chunk_count)
                if mismatch and Path(source).is_file():
                    self._state.remove(collection, source)
                    reset += 1
        if reset:
            logger.warning(
                "Collection '%s': %d file(s) under %s had missing vectors; re-indexing them",
                collection,
                reset,
                root_str,
            )
        return reset

    def collection_stats(self, collection: str) -> dict:
        state_stats = self._state.stats(collection)
        try:
            vectors = self._store.count(collection)
        except Exception:  # noqa: BLE001
            vectors = 0
        return {
            "collection": collection,
            **self._state.collection_info(collection),
            "sync_sources": self._state.list_sources(collection),
            "files": state_stats["files"],
            "chunks": state_stats["chunks"],
            "vectors": vectors,
        }

    def set_collection_description(self, collection: str, description: str) -> None:
        if collection not in self._store.list_collections():
            raise ValueError("知识库不存在")
        self._state.set_description(collection, description)

    @staticmethod
    def _file_issue(path: Path, code: str, message: str, hint: str, *, retryable: bool = True) -> dict:
        return {"source_path": str(path), "code": code, "message": message,
                "hint": hint, "retryable": retryable}

    def retry_failed(self, result: dict, progress=None) -> dict:
        """Retry only paths recorded in a completed task, never prune siblings."""
        collection = result.get("collection")
        if not collection or collection not in self._store.list_collections():
            raise ValueError("原任务知识库已不存在")
        issues = [item for item in result.get("failed_files", []) if item.get("retryable")]
        if not issues:
            raise ValueError("没有可重试的失败文件")
        combined = IndexStats(collection=collection, index_root=result.get("index_root"))
        for issue in issues:
            stats = self.index_path(collection, issue["source_path"], force=True,
                                    base=result.get("index_root"), progress=progress)
            for field in ("files_scanned", "files_indexed", "files_skipped", "files_deduped", "files_removed", "chunks_written", "elapsed_seconds"):
                setattr(combined, field, getattr(combined, field) + getattr(stats, field))
            for field in ("errors", "failed_files", "skipped_files", "low_quality_files"):
                getattr(combined, field).extend(getattr(stats, field))
        return combined.model_dump(mode="json")

    def _prepare_file(
        self,
        collection: str,
        file_path: Path,
        allowed_types: set[ContentType] | None,
        force: bool,
        seen_paths: set[str] | None = None,
        scan_hashes: dict[str, str] | None = None,
    ) -> tuple[_Candidate | None, str | None]:
        """Return (candidate, None) to index, or (None, reason) to skip."""
        try:
            stat = file_path.stat()
        except OSError:
            return None, "skipped"
        size = stat.st_size
        if size > self._settings.indexing.max_file_bytes:
            return None, "too_large"
        # Filter by type before hashing/opening the file.
        parser = self._registry.parser_for(file_path)
        if allowed_types is not None and parser.content_type not in allowed_types:
            return None, "skipped"
        source = str(file_path)
        # Fast path: identical (size, mtime) means identical to the last index,
        # so skip without reading a single byte.
        if not force and self._state.is_unchanged_by_stat(
            collection, source, size, stat.st_mtime
        ):
            return None, "skipped"
        # Stat changed: hash the content to tell a real edit from a mere touch.
        # Stream the hash so large files never need to be fully in memory.
        digest = hashlib.sha256()
        with file_path.open("rb") as handle:
            for block in iter(lambda: handle.read(1024 * 1024), b""):
                digest.update(block)
        file_hash = digest.hexdigest()
        if not force and self._state.is_unchanged(collection, source, file_hash):
            # Content-same touch: refresh the stored stat so the next run takes
            # the fast path instead of hashing again.
            self._state.update_stat(collection, source, size, stat.st_mtime)
            return None, "skipped"
        if not force and self._settings.indexing.dedup_by_content:
            # 1) another file with the same content already accepted in THIS scan
            owner = scan_hashes.get(file_hash) if scan_hashes is not None else None
            # 2) or a previously indexed file, but only if it still exists in
            #    this scan (otherwise it was moved/deleted and we must reindex).
            if owner is None:
                owner = self._state.find_hash_owner(collection, file_hash, source)
                if owner is not None and seen_paths is not None and owner not in seen_paths:
                    owner = None
            if owner is not None:
                logger.info("Skipping duplicate content: %s == %s", file_path, owner)
                return None, "dedup"
        if scan_hashes is not None:
            scan_hashes[file_hash] = str(file_path)
        return (
            _Candidate(
                file_path=file_path,
                parser=parser,
                file_hash=file_hash,
                size=size,
                mtime=stat.st_mtime,
            ),
            None,
        )

    def _build_work(self, collection: str, root: Path, candidate: _Candidate) -> _FileWork:
        """Parse (incl. OCR) and chunk one file in-process (parser thread)."""
        return self._assemble_work(
            collection, root, candidate, candidate.parser.parse(candidate.file_path)
        )

    def _assemble_work(
        self,
        collection: str,
        root: Path,
        candidate: _Candidate,
        blocks: list[TextBlock],
    ) -> _FileWork:
        """Chunk + quality-check already-parsed blocks into a ``_FileWork``."""
        relative_path = self._relative(candidate.file_path, root)

        # Document-level precedence cues (see indexing/precedence.py), copied
        # onto every chunk so any retrieved passage carries them to the agent.
        cues = extract_precedence_cues(blocks)
        precedence_dict = None if cues.is_empty() else cues.to_dict()

        chunks = self._build_chunks(
            collection,
            str(candidate.file_path),
            relative_path,
            candidate.parser.content_type,
            blocks,
            candidate.file_hash,
        )

        # Attach precedence metadata to every chunk. Accounting scope is
        # tagged per chunk: one annual report carries both 合并 and 母公司
        # statements, so a document-level label would be wrong for half of it.
        for chunk in chunks:
            if precedence_dict:
                chunk.metadata["precedence"] = precedence_dict
            scope = accounting_scope(chunk.text)
            if scope:
                chunk.metadata["accounting_scope"] = scope

        quality = assess_text("\n".join(block.text for block in blocks))
        cap = self._settings.indexing.max_chunks_per_file
        truncated = bool(cap) and len(chunks) > cap
        if truncated:
            chunks = chunks[:cap]
        return _FileWork(
            source_path=str(candidate.file_path),
            relative_path=relative_path,
            content_type=candidate.parser.content_type,
            file_hash=candidate.file_hash,
            size=candidate.size,
            mtime=candidate.mtime,
            chunks=chunks,
            low_quality=quality["garbled"],
            truncated=truncated,
            report=infer_report(blocks) if candidate.file_path.suffix.lower() == ".pdf" else None,
        )

    def _parse_timeout(self, candidate: _Candidate) -> float:
        idx = self._settings.indexing
        megabytes = max(0.0, candidate.size / (1024 * 1024))
        return max(0.0, idx.parse_timeout + idx.parse_timeout_per_mb * megabytes)

    def _reocr_low_quality(
        self,
        collection: str,
        root: Path,
        works: list[_FileWork],
        progress: ProgressReporter | None = None,
    ) -> None:
        """Re-extract PDFs whose text layer looks garbled by OCRing every page.

        The quality self-check flags files whose extracted text is mostly wrong
        code points (embedded fonts without a ToUnicode CMap). Their text layer
        exists, so the normal OCR fallback (page text < ``min_text_chars``) never
        triggers; here we force per-page OCR and, if the result is clean, swap in
        the new chunks. No-op when OCR is disabled or ``reocr_low_quality=false``.

        This is by far the slowest stage (seconds per page), so it reports
        ``progress(ocr_pages_done, total_pages, "ocr")`` to keep the UI alive.
        """
        if not self._settings.ocr.enabled or not self._settings.ocr.reocr_low_quality:
            return
        if self._ocr is None:
            return
        targets: list[tuple[_FileWork, Path, Parser, Callable]] = []
        for work in works:
            if not work.low_quality or work.content_type != ContentType.DOCUMENT:
                continue
            source = Path(work.source_path)
            if source.suffix.lower() != ".pdf":
                continue
            parser = self._registry.parser_for(source)
            reparse = getattr(parser, "reparse_with_ocr", None)
            if callable(reparse):
                targets.append((work, source, parser, reparse))
        if not targets:
            return
        logger.warning(
            "Text layer looks garbled in %d PDF(s); re-extracting via per-page OCR "
            "(this is slow): %s",
            len(targets),
            "、".join(work.relative_path for work, *_ in targets),
        )
        page_totals = {
            str(source): self._pdf_page_count(source) for _, source, _, _ in targets
        }
        total_pages = sum(page_totals.values()) or len(targets)

        def report(done: int) -> None:
            if progress is not None:
                progress(done, total_pages, "ocr")

        done_pages = 0
        for work, source, parser, reparse in targets:
            base = done_pages
            file_pages = page_totals.get(str(source), 0)

            def on_page(page: int, _total: int, _base: int = base) -> None:
                report(_base + page)

            try:
                blocks = reparse(source, progress=on_page)
            except Exception:  # noqa: BLE001
                logger.exception("Forced OCR re-parse failed for %s", source)
                done_pages = base + file_pages
                report(done_pages)
                continue
            candidate = _Candidate(
                file_path=source,
                parser=parser,
                file_hash=work.file_hash,
                size=work.size,
                mtime=work.mtime,
            )
            try:
                fixed = self._assemble_work(collection, root, candidate, blocks)
            except Exception:  # noqa: BLE001
                logger.exception("Failed to rebuild work for %s", source)
                done_pages = base + file_pages
                report(done_pages)
                continue
            if not fixed.low_quality:
                logger.info(
                    "Re-extracted %s via OCR (garbled text layer): %d chunks",
                    work.relative_path,
                    len(fixed.chunks),
                )
                work.chunks = fixed.chunks
                work.low_quality = False
                work.truncated = fixed.truncated
                work.report = fixed.report
            done_pages = base + file_pages
            report(done_pages)

    @staticmethod
    def _pdf_page_count(path: Path) -> int:
        try:
            import pymupdf

            with pymupdf.open(path) as document:
                return int(document.page_count)
        except Exception:  # noqa: BLE001
            return 0

    def _candidate_windows(
        self, candidates: list[_Candidate]
    ) -> Iterator[list[_Candidate]]:
        """Split candidates into parse+embed windows that bound peak memory.

        A window closes when it reaches ``index_batch_files`` files or
        ``index_batch_bytes`` of source (whichever first). Either limit set to 0
        disables it; both 0 yields the whole list as a single window.
        """
        if not candidates:
            return
        cfg = self._settings.indexing
        max_files = max(0, cfg.index_batch_files)
        max_bytes = max(0, cfg.index_batch_bytes)
        if not max_files and not max_bytes:
            yield list(candidates)
            return
        window: list[_Candidate] = []
        size = 0
        for candidate in candidates:
            window.append(candidate)
            size += max(0, candidate.size)
            if (max_files and len(window) >= max_files) or (
                max_bytes and size >= max_bytes
            ):
                yield window
                window = []
                size = 0
        if window:
            yield window

    def _build_works(
        self,
        collection: str,
        root: Path,
        candidates: list[_Candidate],
        progress: ProgressReporter | None = None,
    ) -> tuple[list[_FileWork], list[str]]:
        if not candidates:
            if progress is not None:
                progress(0, 0, "parse")
            return [], []
        workers = max(1, self._settings.indexing.max_workers)
        cap = self._settings.indexing.max_chunks_per_file
        works: list[_FileWork] = []
        errors: list[str] = []
        total_files = len(candidates)
        parsed = 0
        via_pool = self._parser_pool is not None

        def note(work: _FileWork) -> None:
            nonlocal parsed
            works.append(work)
            parsed += 1
            # With the subprocess pool, per-file parse progress is reported by
            # parse_many as each file finishes (so the UI is not stuck during a
            # long OCR parse phase). Only report here for the in-process path.
            if progress is not None and not via_pool:
                progress(parsed, total_files, "parse")
            if work.truncated:
                logger.warning(
                    "Truncated %s to %d chunks (MAX_CHUNKS_PER_FILE)",
                    work.relative_path,
                    cap,
                )
                errors.append(
                    f"{work.relative_path}: truncated to {cap} chunks (increase "
                    "KNOWMCP_INDEXING__MAX_CHUNKS_PER_FILE or split the file)"
                )

        if self._parser_pool is not None:
            items = [
                (str(candidate.file_path), self._parse_timeout(candidate))
                for candidate in candidates
            ]
            outcomes = self._parser_pool.parse_many(
                items,
                progress=(
                    (lambda done, total: progress(done, total, "parse"))
                    if progress is not None
                    else None
                ),
            )
            for candidate in candidates:
                key = str(candidate.file_path)
                kind, payload = outcomes.get(key, ("error", "missing result"))
                if kind == "ok":
                    blocks = [
                        TextBlock(text=block["text"], metadata=block["metadata"])
                        for block in payload
                    ]
                    try:
                        note(self._assemble_work(collection, root, candidate, blocks))
                    except Exception as exc:  # noqa: BLE001
                        logger.exception("Failed to chunk %s", key)
                        errors.append(f"{key}: {exc}")
                elif kind == "timeout":
                    logger.warning("Parse timed out: %s", key)
                    errors.append(f"{key}: {payload} (increase "
                                  "KNOWMCP_INDEXING__PARSE_TIMEOUT or speed up the file)")
                else:
                    logger.warning("Parse failed: %s (%s)", key, payload)
                    errors.append(f"{key}: {payload}")
            return works, errors

        if workers == 1:
            for candidate in candidates:
                try:
                    note(self._build_work(collection, root, candidate))
                except Exception as exc:  # noqa: BLE001
                    logger.exception("Failed to parse %s", candidate.file_path)
                    errors.append(f"{candidate.file_path}: {exc}")
            return works, errors

        with ThreadPoolExecutor(max_workers=workers) as executor:
            futures = {
                executor.submit(self._build_work, collection, root, candidate): candidate
                for candidate in candidates
            }
            for future in as_completed(futures):
                candidate = futures[future]
                try:
                    note(future.result())
                except Exception as exc:  # noqa: BLE001
                    logger.exception("Failed to parse %s", candidate.file_path)
                    errors.append(f"{candidate.file_path}: {exc}")
        return works, errors

    def _store_works(
        self,
        collection: str,
        works: list[_FileWork],
        progress: ProgressReporter | None = None,
    ) -> int:
        if not works:
            if progress is not None:
                progress(0, 0, "embed")
            return 0
        total_chunks = sum(len(work.chunks) for work in works)
        written = 0

        def tick(count: int) -> None:
            nonlocal written
            written += count
            if progress is not None:
                progress(written, total_chunks, "embed")

        for work in works:
            _stamp(work.chunks, modified_at=work.mtime)
            # Atomic per file: upsert the new points first, then drop stale
            # points for this source (old content hash) — never a window where
            # the file has no vectors — finally record the manifest.
            self._write_chunks(work.chunks, tick)
            self._store.delete_stale_by_source(
                collection, work.source_path, work.file_hash
            )
            self._state.record(
                collection,
                work.source_path,
                work.file_hash,
                chunk_count=len(work.chunks),
                content_type=work.content_type,
                mtime=work.mtime,
                size=work.size,
            )
            self._state.save_report(collection, report_id(collection, work.source_path),
                                    work.source_path, work.file_hash, work.report)
        return written

    def _write_blocks(
        self,
        collection: str,
        *,
        source_path: str,
        relative_path: str,
        content_type: ContentType,
        blocks: list[TextBlock],
        file_hash: str,
        size: int,
        mtime: float | None = None,
    ) -> int:
        chunks = self._build_chunks(
            collection, source_path, relative_path, content_type, blocks, file_hash
        )
        mtime = mtime if mtime is not None else time.time()
        _stamp(chunks, modified_at=mtime)
        self._write_chunks(chunks)
        self._store.delete_stale_by_source(collection, source_path, file_hash)
        self._state.record(
            collection,
            source_path,
            file_hash,
            chunk_count=len(chunks),
            content_type=content_type,
            mtime=mtime,
            size=size,
        )
        return len(chunks)

    def backfill_timestamps(self) -> int:
        """Give chunks indexed before timestamps existed their file's mtime and
        index time from the manifest (no re-embedding). Returns chunks updated;
        no-op for stores without ``fill_missing_times``."""
        fill = getattr(self._store, "fill_missing_times", None)
        if not callable(fill):
            return 0
        updated = 0
        for collection in self._state.collections():
            times = self._state.times(collection)
            if times:
                updated += fill(collection, times)
        if updated:
            logger.info("Backfilled modified_at/indexed_at for %d chunk(s)", updated)
        return updated

    def _build_chunks(
        self,
        collection: str,
        source_path: str,
        relative_path: str,
        content_type: ContentType,
        blocks: list[TextBlock],
        file_hash: str,
    ) -> list[Chunk]:
        for block in blocks:
            quality = quality_for_metadata(block.metadata)
            if quality is not None:
                block.metadata.setdefault("table_quality", quality)
        chunks: list[Chunk] = []
        pieces = self._splitter.split(blocks)
        safe_texts = self._embedding.split_documents(
            [piece.text for piece in pieces], overlap=self._splitter.chunk_overlap
        )
        safe_pieces = []
        for piece, parts in zip(pieces, safe_texts, strict=True):
            for part_index, text in enumerate(parts):
                metadata = dict(piece.metadata)
                if len(parts) > 1:
                    metadata.update(token_part=part_index, token_parts=len(parts))
                safe_pieces.append((text, metadata))
        for index, (text, piece_metadata) in enumerate(safe_pieces):
            metadata = piece_metadata
            metadata["relative_path"] = relative_path
            _inject_parent_key(metadata)
            chunks.append(
                Chunk(
                    id=Chunk.make_id(collection, source_path, file_hash, index),
                    text=text,
                    collection=collection,
                    source_path=source_path,
                    relative_path=relative_path,
                    content_type=content_type,
                    chunk_index=index,
                    file_hash=file_hash,
                    metadata=metadata,
                )
            )
        return chunks

    def _write_chunks(
        self, chunks: list[Chunk], tick: Callable[[int], None] | None = None
    ) -> None:
        if not chunks:
            return
        batch_size = self._settings.indexing.batch_size
        for start in range(0, len(chunks), batch_size):
            batch = chunks[start : start + batch_size]
            texts = [chunk.text for chunk in batch]
            dense, sparse = self._embedding.embed_documents_full(texts)
            self._store.upsert(batch, dense, sparse)
            if tick is not None:
                tick(len(batch))

    def _prune(self, collection: str, root: Path, seen: set[str]) -> int:
        root_str = str(root).rstrip("\\/")
        prefix = root_str + os.sep
        removed = 0
        for source in list(self._state.sources(collection)):
            if source in seen:
                continue
            if source == root_str or source.startswith(prefix):
                self._store.delete_by_source(collection, source)
                self._state.remove(collection, source)
                removed += 1
        return removed

    def _discover(
        self,
        root: Path,
        base: Path,
        include: Sequence[str],
        exclude: Sequence[str],
        unsupported: list[tuple[Path, str]] | None = None,
    ) -> list[Path]:
        """List indexable files under *root*.

        Excluded directories are pruned (never entered), symlinked/junctioned
        directories are not followed, and the walk aborts with ScanLimitError
        once it exceeds the configured entry/file/byte limits. Files that cannot
        be indexed (binary / unknown format) are appended to *unsupported*.
        """
        unsupported = unsupported if unsupported is not None else []
        if root.is_file():
            reason = self._registry.unsupported_reason(root)
            if reason is not None:
                unsupported.append((root, reason))
                return []
            return [root] if self._keep(root, base, include, exclude) else []
        self._refuse_broad_root(root)
        cfg = self._settings.indexing
        results: list[Path] = []
        entries = total_bytes = 0
        for current, dirs, names in os.walk(root, followlinks=False):
            here = Path(current)
            kept_dirs = []
            for name in sorted(dirs):
                entries += 1
                child = here / name
                if _is_link(child) or self._dir_excluded(child, base, exclude):
                    continue
                kept_dirs.append(name)
            dirs[:] = kept_dirs
            for name in sorted(names):
                entries += 1
                if cfg.max_scan_entries and entries > cfg.max_scan_entries:
                    raise ScanLimitError(
                        "folder_too_large",
                        f"目录过大：已遍历超过 {cfg.max_scan_entries} 个条目仍未结束",
                        "请选择更具体的子文件夹，或在 exclude 中排除无关目录；"
                        "也可调大 KNOWMCP_INDEXING__MAX_SCAN_ENTRIES",
                    )
                candidate = here / name
                if not self._keep(candidate, base, include, exclude):
                    continue
                reason = self._registry.unsupported_reason(candidate)
                if reason is not None:
                    unsupported.append((candidate, reason))
                    continue
                size = self._file_size(candidate)
                if size is None:
                    continue
                results.append(candidate)
                if size <= cfg.max_file_bytes:
                    total_bytes += size
                self._check_scan_totals(len(results), total_bytes)
        return results

    @staticmethod
    def _file_size(path: Path) -> int | None:
        try:
            return path.stat().st_size
        except OSError:
            return None

    def _check_scan_totals(self, files: int, total_bytes: int) -> None:
        cfg = self._settings.indexing
        if cfg.max_scan_files and files > cfg.max_scan_files:
            raise ScanLimitError(
                "folder_too_large",
                f"目录过大：待索引文件超过 {cfg.max_scan_files} 个",
                "请分批导入子文件夹、用 include/exclude 缩小范围；"
                "确认机器能承受后可调大 KNOWMCP_INDEXING__MAX_SCAN_FILES",
            )
        if cfg.max_scan_bytes and total_bytes > cfg.max_scan_bytes:
            raise ScanLimitError(
                "folder_too_large",
                f"目录过大：待索引内容超过 {cfg.max_scan_bytes // 1_000_000} MB",
                "请分批导入子文件夹；确认机器能承受后可调大 "
                "KNOWMCP_INDEXING__MAX_SCAN_BYTES",
            )

    @staticmethod
    def _refuse_broad_root(root: Path) -> None:
        """Never walk a filesystem/drive root: it is never what the user meant."""
        if root.parent == root:
            raise ScanLimitError(
                "path_too_broad",
                f"路径过于宽泛，拒绝索引整个磁盘或根目录：{root}",
                "请选择具体的资料文件夹",
            )

    @staticmethod
    def _dir_excluded(directory: Path, base: Path, exclude: Sequence[str]) -> bool:
        """True when an exclude pattern covers everything inside *directory*.

        Tested with a probe file name so ``**/node_modules/**`` prunes the whole
        subtree instead of visiting every file just to drop it.
        """
        try:
            relative = directory.relative_to(base).as_posix()
        except ValueError:
            relative = directory.name
        return _matches_any(f"{relative}/{_DIR_PROBE}", exclude)

    @staticmethod
    def _report_unsupported(
        stats: IndexStats, scan_root: Path, unsupported: list[tuple[Path, str]]
    ) -> None:
        """Surface files that cannot be indexed instead of dropping them silently."""
        if not unsupported:
            return
        stats.files_scanned += len(unsupported)
        stats.files_skipped += len(unsupported)
        hint = "该格式暂不支持检索；请转换为 PDF/Word/Excel/文本等受支持格式后再导入"
        for path, reason in unsupported[:MAX_UNSUPPORTED_LISTED]:
            stats.skipped_files.append(
                IndexPipeline._file_issue(path, "unsupported_type", reason, hint, retryable=False)
            )
        extra = len(unsupported) - MAX_UNSUPPORTED_LISTED
        if extra > 0:
            stats.skipped_files.append(
                IndexPipeline._file_issue(
                    scan_root, "unsupported_type", f"另有 {extra} 个不支持的文件未逐一列出", hint,
                    retryable=False,
                )
            )

    @staticmethod
    def _relative(file_path: Path, base: Path) -> str:
        try:
            return file_path.relative_to(base).as_posix()
        except ValueError:
            return file_path.name

    @staticmethod
    def _keep(
        candidate: Path, base: Path, include: Sequence[str], exclude: Sequence[str]
    ) -> bool:
        try:
            relative = candidate.relative_to(base).as_posix()
        except ValueError:
            relative = candidate.name
        if not _matches_any(relative, include):
            return False
        if _matches_any(relative, exclude):
            return False
        return True


def _is_link(path: Path) -> bool:
    """Symlink or Windows junction (os.walk would otherwise loop or escape)."""
    if path.is_symlink():
        return True
    isjunction = getattr(os.path, "isjunction", None)  # Python 3.12+
    return bool(isjunction and isjunction(path))


def _matches_any(relative: str, patterns: Sequence[str]) -> bool:
    # Also match a leading "/" version so "**/dir/**" patterns apply to
    # top-level entries (fnmatch's "**/" needs a preceding "/").
    candidates = (relative, "/" + relative)
    for pattern in patterns:
        if pattern in _MATCH_ALL:
            return True
        stripped = pattern.rstrip("/")
        if any(fnmatch(candidate, pattern) or fnmatch(candidate, stripped)
               for candidate in candidates):
            return True
    return False
