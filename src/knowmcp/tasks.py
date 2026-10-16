from __future__ import annotations

import copy
import json
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from .logging import get_logger

logger = get_logger(__name__)


class TaskManager:
    """Shared background job queue (single worker → serialized writes).

    Used by both the MCP `index_path` tool and the Web console so indexing is
    consistent and long jobs never block a tool call.
    """

    def __init__(self, max_workers: int = 1, max_tasks: int = 200,
                 state_path: Path | None = None) -> None:
        self._executor = ThreadPoolExecutor(
            max_workers=max_workers, thread_name_prefix="knowmcp-task"
        )
        self._tasks: dict[str, dict] = {}
        self._max_tasks = max(1, max_tasks)
        self._state_path = state_path
        self._last_saved = 0.0
        self._lock = threading.Lock()
        # Task currently executing in this thread, so a running job can report
        # progress without holding a reference to its own task_id.
        self._local = threading.local()
        if state_path is not None and state_path.exists():
            try:
                saved = json.loads(state_path.read_text(encoding="utf-8"))
                if not isinstance(saved, dict) or any(
                    not isinstance(t, dict) or "status" not in t for t in saved.values()
                ):
                    raise ValueError("Invalid task history")
                self._tasks = saved
                for task in self._tasks.values():
                    if task["status"] in {"queued", "running"}:
                        task.update(status="interrupted", outcome="interrupted",
                                    finished_at=time.time(),
                                    error="Service restarted before task completed; retry incrementally.")
                self._prune()
                self._save()
            except (OSError, ValueError, TypeError):
                logger.exception("Could not recover task history")

    def _prune(self) -> None:
        # Never evict queued/running jobs just to retain completed history.
        for key in list(self._tasks):
            if len(self._tasks) <= self._max_tasks:
                break
            if self._tasks[key]["status"] not in {"queued", "running"}:
                del self._tasks[key]

    def _save(self) -> None:
        """Called under the task lock (or before the manager is published)."""
        if self._state_path is None:
            return
        try:
            self._state_path.parent.mkdir(parents=True, exist_ok=True)
            temporary = self._state_path.with_suffix(".tmp")
            temporary.write_text(json.dumps(self._tasks, ensure_ascii=False), encoding="utf-8")
            temporary.replace(self._state_path)
            self._last_saved = time.monotonic()
        except (OSError, TypeError):
            logger.exception("Could not persist task history")

    @staticmethod
    def _completion(payload) -> dict:
        if not isinstance(payload, dict):
            return {"outcome": "success", "errors": [], "successful_items": 0}
        children = payload.get("results")
        if isinstance(children, list):
            summaries = [TaskManager._completion(child) for child in children]
            errors = [error for summary in summaries for error in summary["errors"]]
            successes = sum(summary["successful_items"] for summary in summaries)
        else:
            errors = list(payload.get("errors") or [])
            if payload.get("status") in {"error", "missing"}:
                errors.append(payload.get("error") or f"Source unavailable: {payload.get('path', '')}")
            successes = sum(payload.get(k, 0) or 0 for k in
                            ("files_indexed", "files_skipped", "files_deduped", "files_removed",
                             "indexed", "removed"))
            if payload.get("status") == "ok":
                successes = max(1, successes)
        outcome = ("partial_success" if successes else "failed") if errors else "success"
        return {"outcome": outcome, "errors": errors, "successful_items": successes}

    @staticmethod
    def _snapshot(task: dict) -> dict:
        result = copy.deepcopy(task)
        start = task.get("started_at") or task.get("created_at") or time.time()
        result["elapsed_seconds"] = round(max(0, (task.get("finished_at") or time.time())-start), 2)
        result["poll_after_seconds"] = 2 if task["status"] in {"queued", "running"} else 0
        payload = task.get("result") or {}
        if isinstance(payload, dict) and "files_indexed" in payload:
            failures = payload.get("failed_files") or []
            result["user_summary"] = {
                "indexed": payload.get("files_indexed", 0), "skipped": payload.get("files_skipped", 0),
                "deduped": payload.get("files_deduped", 0), "failed": len(failures),
                "retry_available": any(item.get("retryable") for item in failures),
                "error_count": len(payload.get("errors") or []),
                "message": f"已入库 {payload.get('files_indexed', 0)} 个文件，跳过 {payload.get('files_skipped', 0)} 个，{len(failures)} 个失败。",
            }
        return result

    def submit(self, func, label: str = "") -> str:
        task_id = uuid.uuid4().hex[:12]
        now = time.time()
        with self._lock:
            self._tasks[task_id] = {
                "id": task_id,
                "label": label,
                "status": "queued",
                "outcome": None,
                "result": None,
                "error": None,
                "progress": None,
                "created_at": now,
                "started_at": None,
                "finished_at": None,
            }
            self._prune()
            self._save()
        self._executor.submit(self._run, task_id, func)
        return task_id

    def _run(self, task_id: str, func) -> None:
        self._local.task_id = task_id
        self._update(task_id, status="running", started_at=time.time())
        try:
            result = func()
            payload = result.model_dump(mode="json") if hasattr(result, "model_dump") else result
            completion = self._completion(payload)
            self._update(task_id, status="done", outcome=completion["outcome"], summary=completion,
                         result=payload, finished_at=time.time())
        except Exception as exc:  # noqa: BLE001
            logger.exception("Task %s failed", task_id)
            message = str(exc)
            lowered = message.lower()
            missing_model = "model" in lowered and any(word in lowered for word in ("cache", "not found", "not available", "does not exist"))
            out_of_memory = isinstance(exc, MemoryError) or "out of memory" in lowered or "cannot allocate memory" in lowered
            if missing_model:
                recovery = {"code": "model_unavailable",
                            "hint": "模型缓存缺失，请准备本地模型后增量重试。"}
            elif out_of_memory:
                recovery = {"code": "memory_low",
                            "hint": "内存不足：释放内存，或降低 KNOWMCP_INDEXING__MAX_WORKERS / 关闭 OCR 后重试。"}
            else:
                recovery = {"code": "task_failed", "hint": "查看错误详情，修正配置或文件后增量重试。"}
            self._update(task_id, status="error", outcome="failed", error=message,
                         recovery=recovery, finished_at=time.time())
        finally:
            self._local.task_id = None

    def list(self, limit: int = 50) -> list[dict]:
        """All tracked tasks, newest first (so a refreshed UI can rediscover
        still-running background jobs)."""
        with self._lock:
            tasks = [self._snapshot(task) for task in self._tasks.values()]
        tasks.sort(key=lambda t: t.get("created_at") or 0, reverse=True)
        return tasks[: max(1, limit)]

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
                self._prune()
                if "status" in fields or time.monotonic() - self._last_saved >= 2:
                    self._save()

    def get(self, task_id: str) -> dict | None:
        with self._lock:
            task = self._tasks.get(task_id)
            return self._snapshot(task) if task else None

    def close(self) -> None:
        self._executor.shutdown(wait=True)


_default: TaskManager | None = None
_default_lock = threading.Lock()


def get_task_manager() -> TaskManager:
    global _default
    with _default_lock:
        if _default is None:
            from .config import get_settings

            _default = TaskManager(state_path=get_settings().data_dir / "tasks.json")
    return _default
