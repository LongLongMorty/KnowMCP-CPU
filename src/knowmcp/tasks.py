from __future__ import annotations

import threading
import uuid
from concurrent.futures import ThreadPoolExecutor

from .logging import get_logger

logger = get_logger(__name__)


class TaskManager:
    """Shared background job queue (single worker → serialized writes).

    Used by both the MCP `index_path` tool and the Web console so indexing is
    consistent and long jobs never block a tool call.
    """

    def __init__(self, max_workers: int = 1, max_tasks: int = 200) -> None:
        self._executor = ThreadPoolExecutor(
            max_workers=max_workers, thread_name_prefix="knowmcp-task"
        )
        self._tasks: dict[str, dict] = {}
        self._max_tasks = max_tasks
        self._lock = threading.Lock()
        # Task currently executing in this thread, so a running job can report
        # progress without holding a reference to its own task_id.
        self._local = threading.local()

    def submit(self, func) -> str:
        task_id = uuid.uuid4().hex[:12]
        with self._lock:
            self._tasks[task_id] = {
                "id": task_id,
                "status": "queued",
                "result": None,
                "error": None,
                "progress": None,
            }
            while len(self._tasks) > self._max_tasks:
                self._tasks.pop(next(iter(self._tasks)))
        self._executor.submit(self._run, task_id, func)
        return task_id

    def _run(self, task_id: str, func) -> None:
        self._local.task_id = task_id
        self._update(task_id, status="running")
        try:
            result = func()
            self._update(task_id, status="done", result=result)
        except Exception as exc:  # noqa: BLE001
            logger.exception("Task %s failed", task_id)
            self._update(task_id, status="error", error=str(exc))
        finally:
            self._local.task_id = None

    def report(self, processed: int, total: int, phase: str = "") -> None:
        """Report progress for the task running in this thread.

        Safe to call from any indexing worker: a no-op outside a task (e.g. when
        indexing is run synchronously or from tests). ``phase`` is a short label
        such as ``"parse"`` or ``"embed"``.
        """
        task_id = getattr(self._local, "task_id", None)
        if not task_id:
            return
        processed = max(0, int(processed))
        total = max(0, int(total))
        percent = round(processed * 100 / total, 1) if total else None
        self._update(
            task_id,
            progress={
                "phase": phase,
                "processed": processed,
                "total": total,
                "percent": percent,
            },
        )

    def _update(self, task_id: str, **fields) -> None:
        with self._lock:
            if task_id in self._tasks:
                self._tasks[task_id].update(fields)

    def get(self, task_id: str) -> dict | None:
        with self._lock:
            task = self._tasks.get(task_id)
            return dict(task) if task else None


_default = TaskManager()


def get_task_manager() -> TaskManager:
    return _default
