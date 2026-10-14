"""TaskManager robustness: history recovery and corrupted-state tolerance."""
from __future__ import annotations

import json
import time

from knowmcp.tasks import TaskManager


def _wait(manager: TaskManager, task_id: str, timeout: float = 5.0) -> dict:
    deadline = time.time() + timeout
    task = manager.get(task_id)
    while task["status"] not in {"done", "error", "interrupted"} and time.time() < deadline:
        time.sleep(0.01)
        task = manager.get(task_id)
    return task


def test_history_persists_and_reloads(tmp_path):
    state = tmp_path / "tasks.json"
    manager = TaskManager(state_path=state)
    try:
        task_id = manager.submit(lambda: {"files_indexed": 3}, label="x")
        assert _wait(manager, task_id)["status"] == "done"
    finally:
        manager.close()
    assert state.exists()

    reopened = TaskManager(state_path=state)
    try:
        task = reopened.get(task_id)
        assert task is not None and task["status"] == "done"
        assert task["label"] == "x"
    finally:
        reopened.close()


def test_running_task_marked_interrupted_on_restart(tmp_path):
    state = tmp_path / "tasks.json"
    state.write_text(
        json.dumps(
            {
                "abc123": {
                    "id": "abc123",
                    "label": "crashed",
                    "status": "running",
                    "outcome": None,
                    "result": None,
                    "error": None,
                    "progress": {"phase": "embed", "processed": 1, "total": 9, "percent": 11.1},
                    "created_at": 1.0,
                    "started_at": 1.0,
                    "finished_at": None,
                }
            }
        ),
        encoding="utf-8",
    )
    manager = TaskManager(state_path=state)
    try:
        task = manager.get("abc123")
        assert task["status"] == "interrupted"
        assert task["outcome"] == "interrupted"
    finally:
        manager.close()


def test_corrupted_history_is_ignored(tmp_path):
    state = tmp_path / "tasks.json"
    state.write_text("{ not valid json", encoding="utf-8")
    manager = TaskManager(state_path=state)  # must not raise
    try:
        assert manager.list() == []
    finally:
        manager.close()
