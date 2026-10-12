from __future__ import annotations

import os
import threading
from pathlib import Path

from .config import WatchSettings, WatchTarget
from .indexing import IndexPipeline
from .logging import get_logger
from .tasks import TaskManager

logger = get_logger(__name__)

try:  # pragma: no cover - depends on optional dependency
    from watchdog.events import FileSystemEventHandler
    from watchdog.observers import Observer

    WATCHDOG_AVAILABLE = True
except ImportError:  # pragma: no cover
    FileSystemEventHandler = object  # type: ignore[assignment,misc]
    Observer = None  # type: ignore[assignment]
    WATCHDOG_AVAILABLE = False


class _Handler(FileSystemEventHandler):  # type: ignore[misc]
    def __init__(self, watcher: FileWatcher) -> None:
        self._watcher = watcher

    def on_any_event(self, event) -> None:  # noqa: ANN001
        if getattr(event, "is_directory", False):
            return
        if getattr(event, "event_type", "") not in {
            "created",
            "modified",
            "deleted",
            "moved",
        }:
            return
        self._watcher.submit(event.src_path)
        destination = getattr(event, "dest_path", None)
        if destination:
            self._watcher.submit(destination)


class FileWatcher:
    """Watches configured directories and keeps collections in sync.

    Events are debounced and coalesced, then applied through the index pipeline:
    existing files are (re)indexed incrementally, deleted files are removed.
    """

    def __init__(
        self,
        settings: WatchSettings,
        pipeline: IndexPipeline,
        tasks: TaskManager | None = None,
    ) -> None:
        self._settings = settings
        self._pipeline = pipeline
        # When a TaskManager is provided, watcher work is queued on the same
        # single worker as MCP/Web indexing, so a burst of file changes never
        # runs embedding concurrently with (and starves) another index job.
        self._tasks = tasks
        self._observer = None
        self._lock = threading.Lock()
        self._pending: dict[str, str] = {}
        self._timer: threading.Timer | None = None
        self._stopped = threading.Event()
        self._targets: list[tuple[Path, WatchTarget]] = [
            (Path(target.path).expanduser().resolve(), target)
            for target in settings.targets
        ]

    @property
    def targets(self) -> list[tuple[Path, WatchTarget]]:
        return list(self._targets)

    def start(self) -> bool:
        if not self._settings.enabled:
            logger.info("File watcher disabled")
            return False
        if not WATCHDOG_AVAILABLE:
            logger.warning("watchdog is not installed; file watcher disabled")
            return False
        if not self._targets:
            logger.warning("File watcher enabled but no targets configured")
            return False
        observer = Observer()
        handler = _Handler(self)
        scheduled = 0
        for base, target in self._targets:
            if not base.exists():
                logger.warning("Watch target does not exist: %s", base)
                continue
            observer.schedule(handler, str(base), recursive=True)
            logger.info("Watching %s -> collection '%s'", base, target.collection)
            scheduled += 1
        if scheduled == 0:
            return False
        observer.daemon = True
        observer.start()
        self._observer = observer
        return True

    def stop(self) -> None:
        self._stopped.set()
        with self._lock:
            if self._timer is not None:
                self._timer.cancel()
                self._timer = None
        if self._observer is not None:
            self._observer.stop()
            self._observer.join(timeout=5)
            self._observer = None

    def submit(self, raw_path: str) -> None:
        path = Path(raw_path)
        try:
            # Resolve so stored source paths match what index_path records
            # (avoids orphaned vectors when deleting watched files).
            path = path.resolve()
        except OSError:
            path = Path(os.path.abspath(raw_path))
        if self._match_target(path) is None:
            return
        key = os.path.normcase(str(path))
        with self._lock:
            self._pending[key] = str(path)
            if self._stopped.is_set():
                return
            if self._timer is not None:
                self._timer.cancel()
            self._timer = threading.Timer(self._settings.debounce_seconds, self._flush)
            self._timer.daemon = True
            self._timer.start()

    def flush(self) -> None:
        with self._lock:
            paths = list(self._pending.values())
            self._pending.clear()
            self._timer = None
        if paths:
            self.process_paths(paths)

    def process_paths(self, paths: list[str]) -> None:
        """Apply a batch of changed paths.

        Queued on the shared indexing worker when one is configured (so it never
        runs concurrently with MCP/Web indexing); otherwise runs inline (tests).
        """
        if self._tasks is not None:
            self._tasks.submit(lambda: self._apply(paths))
        else:
            self._apply(paths)

    def _apply(self, paths: list[str]) -> None:
        progress = self._tasks.report if self._tasks is not None else None
        for raw in paths:
            path = Path(raw)
            target = self._match_target(path)
            if target is None:
                continue
            try:
                if path.exists() and path.is_file():
                    self._pipeline.index_path(
                        target.collection,
                        path,
                        include=target.include,
                        exclude=target.exclude,
                        base=target.path,
                        progress=progress,
                    )
                    logger.info("Reindexed %s -> %s", path, target.collection)
                else:
                    self._pipeline.delete_document(target.collection, str(path))
                    logger.info("Removed %s -> %s", path, target.collection)
            except Exception:  # noqa: BLE001
                logger.exception("File watcher failed to process %s", path)

    def _flush(self) -> None:
        try:
            self.flush()
        except Exception:  # noqa: BLE001
            logger.exception("File watcher flush failed")

    def _match_target(self, path: Path) -> WatchTarget | None:
        try:
            resolved = Path(os.path.normcase(str(path.resolve())))
        except OSError:
            resolved = Path(os.path.normcase(str(path)))
        best: WatchTarget | None = None
        best_length = -1
        for base, target in self._targets:
            base_norm = Path(os.path.normcase(str(base)))
            try:
                resolved.relative_to(base_norm)
            except ValueError:
                continue
            length = len(str(base_norm))
            if length > best_length:
                best_length = length
                best = target
        return best
