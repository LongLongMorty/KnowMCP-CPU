from __future__ import annotations

import hashlib
import os
import threading
import time
from collections.abc import Callable, Sequence
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass
from fnmatch import fnmatch
from pathlib import Path

from ..chunking import ChunkSplitter
from ..config import Settings
from ..embeddings.base import EmbeddingProvider
from ..logging import get_logger
from ..models import Chunk, ContentType, IndexStats
from ..ocr import build_ocr
from ..ocr.cache import CachingOcrEngine
from ..parsers import ParserRegistry
from ..parsers.base import Parser, TextBlock
from ..parsers.html import HtmlParser
from ..quality import assess_text
from ..services.web import WebFetcher
from ..vectorstore.base import VectorStore
from .cpu_priority import indexing_priority
from .state import IndexState

logger = get_logger(__name__)

_MATCH_ALL = {"**/*", "**", "*"}


def _stamp(chunks: list[Chunk], *, modified_at: float) -> None:
    indexed_at = time.time()
    for chunk in chunks:
        chunk.modified_at = modified_at
        chunk.indexed_at = indexed_at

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
            spreadsheet_rows_per_block=settings.indexing.spreadsheet_rows_per_block,
            spreadsheet_max_blocks=settings.indexing.max_chunks_per_file,
            office_enabled=settings.office.enabled,
            office_soffice=settings.office.soffice_path,
            office_timeout=settings.office.timeout,
            html_to_markdown=settings.parsers.html_to_markdown,
        )
        self._splitter = splitter or ChunkSplitter(
            chunk_size=settings.indexing.chunk_size,
            chunk_overlap=settings.indexing.chunk_overlap,
        )
        self._fetcher = fetcher
        self._html_parser = HtmlParser()
        self._warned_chunk_truncation = False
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
                "spreadsheet_rows_per_block": settings.indexing.spreadsheet_rows_per_block,
                "spreadsheet_max_blocks": settings.indexing.max_chunks_per_file,
                "office_enabled": settings.office.enabled,
                "office_soffice": settings.office.soffice_path,
                "office_timeout": settings.office.timeout,
                "html_to_markdown": settings.parsers.html_to_markdown,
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

    def _warn_chunk_truncation(self) -> None:
        """Warn once if chunks can exceed the embedding model's token budget.

        Chunks are split by characters; if a chunk is longer than the model's
        token limit, sentence-transformers silently truncates it at encode time,
        so the tail is stored but never embedded (and cannot be retrieved).
        """
        if self._warned_chunk_truncation:
            return
        self._warned_chunk_truncation = True
        try:
            limit = self._embedding.health().get("max_seq_length")
        except Exception:  # noqa: BLE001
            return
        size = self._settings.indexing.chunk_size
        if limit and size > int(limit):
            logger.warning(
                "KNOWMCP_INDEXING__CHUNK_SIZE=%d 字符 超过嵌入模型的 token 上限 %d："
                "每块超出部分不会被嵌入、无法检索。建议把 CHUNK_SIZE 降到 ≤ %d"
                "（或换成长上下文模型）。",
                size, int(limit), int(limit),
            )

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
    ) -> IndexStats:
        with self._collection_lock(collection), indexing_priority(
            self._settings.indexing.low_priority
        ):
            return self._index_path(
                collection,
                path,
                include=include,
                exclude=exclude,
                content_types=content_types,
                force=force,
                base=base,
                progress=progress,
            )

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
        self._warn_chunk_truncation()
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

        files = list(self._discover(scan_root, base_root, include_patterns, exclude_patterns))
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

        parse_started = time.perf_counter()
        stats.phase_seconds["scan"] = round(parse_started - started, 3)
        works, errors = self._build_works(collection, base_root, candidates, progress)
        self._reocr_low_quality(collection, base_root, works)
        stats.phase_seconds["parse_chunk"] = round(time.perf_counter() - parse_started, 3)
        stats.errors.extend(errors)
        for candidate in candidates:
            prefix = str(candidate.file_path) + ": "
            for error in errors:
                if error.startswith(prefix):
                    stats.failed_files.append(self._file_issue(candidate.file_path, "parse_failed", error[len(prefix):], "检查文件格式或解析超时设置后重试"))
        empty = [work for work in works if not work.chunks]
        for work in empty:
            stats.errors.append(f"{work.source_path}: no extracted text")
            stats.failed_files.append(self._file_issue(Path(work.source_path), "no_text", "未提取到可检索文字", "扫描件请启用 OCR，其他文件请检查内容后重试"))
        works = [work for work in works if work.chunks]
        stats.files_indexed = len(works)
        stats.low_quality_files = sorted(
            work.relative_path for work in works if work.low_quality
        )
        if stats.low_quality_files:
            logger.warning(
                "Low-quality text extraction in %d file(s): %s. Scanned/CNKI PDFs "
                "may need OCR (set KNOWMCP_OCR__ENABLED=true).",
                len(stats.low_quality_files),
                ", ".join(stats.low_quality_files),
            )
        # Parse everything first, then embed. Overlapping the two was measured
        # slower (133s -> 147s on data/corpus): OCR and the embedding model each
        # already use every core, so running them together only adds contention.
        store_started = time.perf_counter()
        stats.chunks_written = self._store_works(collection, works, progress)
        stats.phase_seconds["embed_store"] = round(time.perf_counter() - store_started, 3)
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
            self._store.delete_by_source(collection, source)
            self._state.remove(collection, source)

    def delete_collection(self, collection: str) -> None:
        with self._collection_lock(collection):
            self._store.delete_collection(collection)
            for source in list(self._state.sources(collection)):
                self._state.remove(collection, source)
            # Otherwise the next reconcile would silently re-create it.
            self._state.unregister_source(collection)
            self._state.delete_collection_info(collection)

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
        counts = self._store.source_counts(collection)
        if counts is None:
            return 0
        root_str = str(Path(root).expanduser().resolve()).rstrip("\\/")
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
        prefix = root_str + os.sep
        reset = 0
        with self._collection_lock(collection):
            for source, chunk_count in self._state.entries(collection):
                if source != root_str and not source.startswith(prefix):
                    continue
                if counts.get(source, 0) != chunk_count:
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
        chunks = self._build_chunks(
            collection,
            str(candidate.file_path),
            relative_path,
            candidate.parser.content_type,
            blocks,
            candidate.file_hash,
        )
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
        )

    def _parse_timeout(self, candidate: _Candidate) -> float:
        idx = self._settings.indexing
        megabytes = max(0.0, candidate.size / (1024 * 1024))
        return max(0.0, idx.parse_timeout + idx.parse_timeout_per_mb * megabytes)

    def _reocr_low_quality(
        self, collection: str, root: Path, works: list[_FileWork]
    ) -> None:
        """Re-extract PDFs whose text layer looks garbled by OCRing every page.

        The quality self-check flags files whose extracted text is mostly wrong
        code points (embedded fonts without a ToUnicode CMap). Their text layer
        exists, so the normal OCR fallback (page text < ``min_text_chars``) never
        triggers; here we force per-page OCR and, if the result is clean, swap in
        the new chunks. No-op when OCR is disabled or ``reocr_low_quality=false``.
        """
        if not self._settings.ocr.enabled or not self._settings.ocr.reocr_low_quality:
            return
        if self._ocr is None:
            return
        for work in works:
            if not work.low_quality or work.content_type != ContentType.DOCUMENT:
                continue
            source = Path(work.source_path)
            if source.suffix.lower() != ".pdf":
                continue
            parser = self._registry.parser_for(source)
            reparse = getattr(parser, "reparse_with_ocr", None)
            if not callable(reparse):
                continue
            try:
                blocks = reparse(source)
            except Exception:  # noqa: BLE001
                logger.exception("Forced OCR re-parse failed for %s", source)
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
        chunks: list[Chunk] = []
        for index, piece in enumerate(self._splitter.split(blocks)):
            metadata = dict(piece.metadata)
            metadata["relative_path"] = relative_path
            chunks.append(
                Chunk(
                    id=Chunk.make_id(collection, source_path, file_hash, index),
                    text=piece.text,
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
    ) -> list[Path]:
        if root.is_file():
            if self._registry.is_binary(root):
                return []
            return [root] if self._keep(root, base, include, exclude) else []
        results: list[Path] = []
        for candidate in root.rglob("*"):
            if not candidate.is_file():
                continue
            if self._registry.is_binary(candidate):
                continue
            if self._keep(candidate, base, include, exclude):
                results.append(candidate)
        return results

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
