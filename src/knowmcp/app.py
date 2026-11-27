from __future__ import annotations

import threading
from pathlib import Path

from . import __version__
from .config import Settings, get_settings
from .embeddings import build_embedding_provider
from .hardware import resolve_resources
from .indexing import IndexPipeline, IndexState
from .logging import get_logger
from .models import HealthStatus
from .reports import ReportService
from .rerank import NoopReranker, build_reranker
from .services import (
    AnswerAuditService,
    EvidenceLedger,
    FactsService,
    RetrievalService,
)
from .sync import SyncService
from .tasks import get_task_manager
from .vectorstore import build_vector_store
from .watcher import FileWatcher

logger = get_logger(__name__)


class App:
    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        # Size auto (0) workers/threads to this machine before anything reads them.
        self.resources = resolve_resources(settings)
        self.embedding = build_embedding_provider(
            settings.embedding, cache_dir=settings.data_dir
        )
        self.store = build_vector_store(settings)
        self.state = IndexState(settings.manifest_path, wal_mode=settings.indexing.wal_mode)
        self.pipeline = IndexPipeline(
            settings, self.embedding, self.store, self.state
        )
        self.reranker = build_reranker(settings.rerank)
        multiplier = (
            1
            if isinstance(self.reranker, NoopReranker)
            else settings.rerank.candidate_multiplier
        )
        self.retrieval = RetrievalService(
            self.embedding,
            self.store,
            reranker=self.reranker,
            candidate_multiplier=multiplier,
            min_score=settings.retrieval.min_score,
            max_per_source=settings.retrieval.max_per_source,
            near_dedup=settings.retrieval.near_dedup,
            max_limit=settings.retrieval.max_limit,
            max_response_chars=settings.retrieval.max_response_chars,
            clue_slots=settings.retrieval.clue_slots,
        )
        self.watcher = FileWatcher(
            settings.watch, self.pipeline, tasks=get_task_manager()
        )
        self.reports = ReportService(self.state, self.retrieval, settings)
        self.facts = FactsService(self.store)
        self.ledger = EvidenceLedger(self.state)
        self.audit = AnswerAuditService(
            self.state, self.store, self.ledger, facts=self.facts
        )
        self.sync = SyncService(settings, self.pipeline, self.state, get_task_manager())
        self._preload_thread: threading.Thread | None = None

    def _register_known_sources(self) -> None:
        """Make folders that were already configured or uploaded sync sources:
        WATCH__TARGETS entries, and the Web console's per-collection upload
        folders (data/corpus/<collection>) for collections that exist."""
        if not self.settings.sync.enabled:
            return
        for target in self.settings.watch.targets:
            self.sync.register(
                target.collection, target.path, include=target.include, exclude=target.exclude
            )
        corpus = self.settings.corpus_dir
        if corpus.is_dir():
            try:
                existing = set(self.store.list_collections())
            except Exception:  # noqa: BLE001
                existing = set()
            for folder in corpus.iterdir():
                if folder.is_dir() and folder.name in existing:
                    self.sync.register(folder.name, folder)

    def _warn_unmigrated_qdrant(self) -> None:
        """The manifest can say "already indexed" while the (new) SQLite store
        is empty, e.g. right after switching from embedded Qdrant. Re-indexing
        would then skip every file, so tell the user how to fix it."""
        if self.settings.store.backend.lower() != "sqlite":
            return
        legacy = self.settings.qdrant.path
        if not legacy or not Path(legacy).exists():
            return
        try:
            stored = set(self.store.list_collections())
            missing = [c for c in self.state.collections() if c not in stored]
        except Exception:  # noqa: BLE001
            return
        if missing:
            logger.warning(
                "Collections %s are recorded in the manifest but missing from the SQLite "
                "store (%s). Run `python scripts/migrate_qdrant_to_sqlite.py` to copy them "
                "from %s without re-embedding, or re-index with force=true.",
                missing,
                self.settings.vector_db_path,
                legacy,
            )

    def bootstrap(self) -> None:
        self._warn_unmigrated_qdrant()
        try:
            self.pipeline.backfill_timestamps()
        except Exception:  # noqa: BLE001
            logger.exception("Could not backfill chunk timestamps")
        try:
            self._register_known_sources()
        except Exception:  # noqa: BLE001
            logger.exception("Could not register sync sources")
        default = self.settings.indexing.default_collection
        try:
            self.pipeline.ensure_collection(default)
            logger.info("Ready. Default collection: %s", default)
        except Exception as exc:  # noqa: BLE001
            logger.warning(
                "Could not ensure default collection '%s': %s", default, exc
            )
        if self.settings.embedding.preload:
            # Warm the model in the background so startup and the first request
            # are not blocked for ~tens of seconds on a cold CPU.
            self._preload_thread = threading.Thread(
                target=self._preload_embedding, name="knowmcp-preload", daemon=True
            )
            self._preload_thread.start()

    def _preload_embedding(self) -> None:
        warm = getattr(self.store, "warm", None)
        if callable(warm):
            try:
                warm()
            except Exception as exc:  # noqa: BLE001
                logger.warning("Vector store preload failed: %s", exc)
        try:
            self.embedding.embed_query("warmup")
            logger.info("Embedding model preloaded")
        except Exception as exc:  # noqa: BLE001
            logger.warning("Embedding preload failed: %s", exc)

    def health(self) -> HealthStatus:
        embedding_health = self.embedding.health()
        try:
            store_health = self.store.health()
            status = "ok" if store_health.get("status") == "ok" else "degraded"
        except Exception as exc:  # noqa: BLE001
            store_health = {"backend": "unknown", "status": "error", "detail": str(exc)}
            status = "degraded"
        ocr = self.pipeline.ocr
        return HealthStatus(
            status=status,
            version=__version__,
            retrieval_ready=bool(embedding_health.get("loaded")),
            embedding=embedding_health,
            vectorstore=store_health,
            reranker=self.reranker.health(),
            ocr=ocr.health() if ocr is not None else {"enabled": False},
            watcher={
                "enabled": self.settings.watch.enabled,
                "targets": [
                    {"path": str(base), "collection": target.collection}
                    for base, target in self.watcher.targets
                ],
            },
            sync=self._sync_health(),
            resources=self.resources,
        )

    def _sync_health(self) -> dict:
        try:
            status = self.sync.status()
        except Exception as exc:  # noqa: BLE001
            return {"enabled": self.settings.sync.enabled, "error": str(exc)}
        sources = status.pop("sources")
        status["sources"] = len(sources)
        status["failing"] = [
            {"collection": s["collection"], "path": s["path"], "status": s["last_status"],
             "error": s["last_error"]}
            for s in sources if s["last_status"] in {"error", "missing", "partial"}
        ]
        return status


    def close(self) -> None:
        try:
            close = getattr(self.embedding, "close", None)
            if callable(close):
                close()
        except Exception:  # noqa: BLE001
            logger.debug("Embedding close failed", exc_info=True)
        try:
            self.sync.stop()
        except Exception:  # noqa: BLE001
            logger.debug("Sync stop failed", exc_info=True)
        try:
            self.watcher.stop()
        except Exception:  # noqa: BLE001
            logger.debug("Watcher stop failed", exc_info=True)
        try:
            self.pipeline.close()
        except Exception:  # noqa: BLE001
            logger.debug("Pipeline close failed", exc_info=True)
        try:
            self.state.close()
        except Exception:  # noqa: BLE001
            logger.debug("State close failed", exc_info=True)
        try:
            self.store.close()
        except Exception:  # noqa: BLE001
            logger.debug("Vector store close failed", exc_info=True)


_app: App | None = None
_app_lock = threading.Lock()


def get_app() -> App:
    global _app
    if _app is None:
        with _app_lock:
            if _app is None:
                _app = App(get_settings())
    return _app


def reset_app() -> None:
    global _app
    with _app_lock:
        _app = None
