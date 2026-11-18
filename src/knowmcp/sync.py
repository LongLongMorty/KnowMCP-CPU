"""Keep indexed folders in sync with disk.

Registered folders ("sync sources") are re-scanned incrementally at startup,
every ``SYNC__INTERVAL_MINUTES`` and on demand. A re-scan is cheap (unchanged
files are skipped by size/mtime; ~0.1s for 1000 files), so this reconcile is
what guarantees correctness: it picks up edits and deletions made while the
server was off, retries files that failed before (e.g. locked by Word), and
re-embeds files whose vectors went missing. The file watcher only shortens
the delay between a change and its indexing.
"""

from __future__ import annotations

import threading
import time
from collections.abc import Callable
from pathlib import Path

from .config import Settings
from .indexing import IndexPipeline, IndexState
from .logging import get_logger
from .models import ContentType, IndexStats
from .tasks import TaskManager

logger = get_logger(__name__)


class SyncService:
    def __init__(
        self,
        settings: Settings,
        pipeline: IndexPipeline,
        state: IndexState,
        tasks: TaskManager,
    ) -> None:
        self._settings = settings
        self._pipeline = pipeline
        self._state = state
        self._tasks = tasks
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._lock = threading.Lock()
        self._queued = False  # a scheduled reconcile is waiting in the task queue
        self._last_run_at: float | None = None
        self._next_run_at: float | None = None

    # ------------------------------------------------------------ registry

    def register(
        self,
        collection: str,
        path: str | Path,
        *,
        include: list[str] | None = None,
        exclude: list[str] | None = None,
        content_types: list[str] | None = None,
    ) -> bool:
        """Register a folder (files are not registered). Returns True if added."""
        root = Path(path).expanduser().resolve()
        if not root.is_dir():
            return False
        self._state.register_source(
            collection, str(root), include=include, exclude=exclude, content_types=content_types
        )
        return True

    def unregister(self, collection: str, path: str | None = None) -> int:
        resolved = str(Path(path).expanduser().resolve()) if path else None
        return self._state.unregister_source(collection, resolved)

    def sources(self, collection: str | None = None) -> list[dict]:
        return self._state.list_sources(collection)

    def index_and_register(
        self,
        collection: str,
        path: str | Path,
        *,
        keep_synced: bool | None = None,
        include: list[str] | None = None,
        exclude: list[str] | None = None,
        content_types: list[ContentType] | None = None,
        force: bool = False,
        progress: Callable | None = None,
    ) -> IndexStats:
        """Index *path*; if it is a folder and keep_synced (default from
        settings), register it so it stays in sync afterwards."""
        if keep_synced is None:
            keep_synced = self._settings.sync.enabled and self._settings.sync.register_on_index
        stats = self._pipeline.index_path(
            collection, path, include=include, exclude=exclude,
            content_types=content_types, force=force, progress=progress, _keep_synced=keep_synced,
        )
        types = [ct.value for ct in content_types] if content_types else None
        if keep_synced and self.register(
            collection, path, include=include, exclude=exclude, content_types=types
        ):
            root = str(Path(path).expanduser().resolve())
            self._record(collection, root, stats)
        return stats

    # ------------------------------------------------------------ reconcile

    def _record(self, collection: str, path: str, stats: IndexStats) -> None:
        status = "ok" if not stats.errors else "partial"
        self._state.record_sync(
            collection, path, status=status,
            error=stats.errors[0][:500] if stats.errors else None,
            indexed=stats.files_indexed, removed=stats.files_removed,
            errors=len(stats.errors), elapsed=stats.elapsed_seconds,
        )

    def reconcile_source(self, source: dict) -> dict:
        """Bring one registered folder in line with disk. Never raises."""
        collection, path = source["collection"], source["path"]
        root = Path(path)
        if not root.is_dir():
            # Do not prune: the folder may be on an unplugged drive or a share
            # that is temporarily offline. Keep the vectors, report it.
            self._state.record_sync(collection, path, status="missing",
                                    error=f"folder not found: {path}")
            logger.warning("Sync source missing, kept its vectors: %s -> %s", path, collection)
            return {"collection": collection, "path": path, "status": "missing"}
        try:
            healed = self._pipeline.heal_missing(collection, root)
            types = (
                [ContentType(ct) for ct in source["content_types"]]
                if source.get("content_types") else None
            )
            stats = self._pipeline.index_path(
                collection, root, include=source.get("include"), exclude=source.get("exclude"),
                content_types=types, base=root,
            )
        except Exception as exc:  # noqa: BLE001
            logger.exception("Sync failed for %s -> %s", path, collection)
            self._state.record_sync(collection, path, status="error", error=str(exc)[:500])
            return {"collection": collection, "path": path, "status": "error", "error": str(exc)}
        self._record(collection, path, stats)
        if stats.files_indexed or stats.files_removed or healed:
            logger.info(
                "Synced %s -> %s: indexed=%d removed=%d healed=%d errors=%d",
                path, collection, stats.files_indexed, stats.files_removed, healed,
                len(stats.errors),
            )
        return {
            "collection": collection, "path": path,
            "status": "ok" if not stats.errors else "partial",
            "indexed": stats.files_indexed, "removed": stats.files_removed,
            "healed": healed, "errors": stats.errors[:20],
        }

    def reconcile(self, collection: str | None = None) -> dict:
        """Reconcile every registered source (optionally of one collection)."""
        started = time.perf_counter()
        results = [self.reconcile_source(s) for s in self.sources(collection)]
        self._last_run_at = time.time()
        return {"sources": len(results), "elapsed_seconds": round(time.perf_counter() - started, 3),
                "results": results}

    def submit(self, collection: str | None = None) -> str:
        """Queue a reconcile on the shared indexing worker; returns task_id."""
        scope = f"（{collection}）" if collection else ""
        return self._tasks.submit(lambda: self.reconcile(collection),
                                  label=f"同步对账{scope}")

    def _scheduled(self) -> None:
        with self._lock:
            self._queued = False
        self.reconcile()

    def schedule(self) -> str | None:
        """Queue a full reconcile unless one is already waiting in the queue
        (a long index job must not pile up periodic runs behind it)."""
        with self._lock:
            if self._queued:
                return None
            self._queued = True
        return self._tasks.submit(self._scheduled, label="同步对账（定时）")

    # ------------------------------------------------------------ lifecycle

    def start(self) -> None:
        sync = self._settings.sync
        if self._thread is not None:
            return
        if self._state.list_recoveries():
            self._tasks.submit(self.recover_interrupted, label="恢复中断的索引")
        if not sync.enabled:
            return
        self._stop.clear()
        self._thread = threading.Thread(target=self._loop, name="knowmcp-sync", daemon=True)
        self._thread.start()

    def recover_interrupted(self) -> dict:
        results = []
        for item in self._state.list_recoveries():
            try:
                stats = self._pipeline.index_path(
                    item["collection"], item["path"], force=True,
                    include=item["include"], exclude=item["exclude"],
                    content_types=[ContentType(value) for value in item["content_types"]]
                    if item["content_types"] is not None else None,
                    base=item["base_path"],
                    _recovery_id=item["id"], _keep_synced=item["keep_synced"],
                )
                results.append({"path": item["path"], "errors": stats.errors})
            except Exception as exc:  # noqa: BLE001
                logger.exception("Interrupted indexing recovery failed: %s", item["path"])
                self._state.fail_recovery(item["id"], str(exc))
                results.append({"path": item["path"], "status": "error", "error": str(exc)})
        return {"results": results}

    def _loop(self) -> None:
        sync = self._settings.sync
        interval = max(0.0, sync.interval_minutes) * 60
        if sync.on_startup:
            self.schedule()
        if interval <= 0:
            return
        while True:
            self._next_run_at = time.time() + interval
            if self._stop.wait(interval):
                return
            self.schedule()

    def stop(self) -> None:
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=5)
            self._thread = None

    def status(self, collection: str | None = None) -> dict:
        sync = self._settings.sync
        return {
            "enabled": sync.enabled,
            "interval_minutes": sync.interval_minutes,
            "last_run_at": self._last_run_at,
            "next_run_at": self._next_run_at if self._thread is not None else None,
            "sources": self.sources(collection),
            "recoveries": self._state.list_recoveries(collection),
        }
