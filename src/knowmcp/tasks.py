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

    def submit(self, func) -> str:
        task_id = uuid.uuid4().hex[:12]
        with self._lock:
            self._tasks[task_id] = {
                "id": task_id,
                "status": "queued",
                "result": None,
                "error": None,
            }
            while len(self._tasks) > self._max_tasks:
                self._tasks.pop(next(iter(self._tasks)))
        self._executor.submit(self._run, task_id, func)
        return task_id

    def _run(self, task_id: str, func) -> None:
        self._update(task_id, status="running")
        try:
            result = func()
            self._update(task_id, status="done", result=result)
        except Exception as exc:  # noqa: BLE001
            logger.exception("Task %s failed", task_id)
            self._update(task_id, status="error", error=str(exc))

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
