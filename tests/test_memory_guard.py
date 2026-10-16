from __future__ import annotations

import sys
from types import SimpleNamespace

import psutil
import pytest

from knowmcp.indexing import pipeline as pipeline_module
from knowmcp.indexing.memory_guard import check_memory


def _vm(percent: float = 99.0) -> SimpleNamespace:
    return SimpleNamespace(percent=percent, used=int(percent), total=100)


def test_check_memory_raises_over_threshold(monkeypatch) -> None:
    monkeypatch.setattr(psutil, "virtual_memory", lambda: _vm(99.0))
    with pytest.raises(MemoryError) as excinfo:
        check_memory(85.0, context="unit-context")
    assert "unit-context" in str(excinfo.value)


def test_check_memory_passes_under_threshold(monkeypatch) -> None:
    monkeypatch.setattr(psutil, "virtual_memory", lambda: _vm(10.0))
    assert check_memory(85.0) is None


def test_check_memory_disabled_when_threshold_zero(monkeypatch) -> None:
    def boom():  # must never be consulted when the check is disabled
        raise AssertionError("psutil should not be called when threshold <= 0")

    monkeypatch.setattr(psutil, "virtual_memory", boom)
    assert check_memory(0) is None


def test_check_memory_skips_without_psutil(monkeypatch) -> None:
    # sys.modules[name] = None makes ``import psutil`` raise ImportError.
    monkeypatch.setitem(sys.modules, "psutil", None)
    assert check_memory(85.0) is None


def test_missing_psutil_warns_once(monkeypatch, caplog) -> None:
    from knowmcp.indexing import memory_guard

    monkeypatch.setitem(sys.modules, "psutil", None)
    monkeypatch.setattr(memory_guard, "_warned_missing", False)
    with caplog.at_level("WARNING", logger=memory_guard.logger.name):
        check_memory(85.0)
        check_memory(85.0)
    warnings = [r for r in caplog.records if "psutil is not installed" in r.getMessage()]
    assert len(warnings) == 1


def test_memory_guard_stops_before_first_window(app, corpus, monkeypatch) -> None:
    monkeypatch.setattr(psutil, "virtual_memory", lambda: _vm(99.0))
    app.settings.indexing.memory_threshold_percent = 85
    app.settings.indexing.index_batch_files = 1

    stats = app.pipeline.index_path("mem", corpus)  # must not raise

    assert stats.files_indexed == 0
    assert stats.failed_files and all(f["code"] == "memory_low" for f in stats.failed_files)
    assert any("内存" in error for error in stats.errors)


def test_memory_guard_keeps_finished_windows(app, corpus, monkeypatch) -> None:
    calls = {"n": 0}

    def flaky(threshold: float, context: str = "") -> None:
        calls["n"] += 1
        if calls["n"] >= 2:
            raise MemoryError("simulated low memory")

    monkeypatch.setattr(pipeline_module, "check_memory", flaky)
    app.settings.indexing.index_batch_files = 1  # one file per window -> 2 windows

    stats = app.pipeline.index_path("mem2", corpus)

    assert stats.files_indexed == 1  # first window committed before the stop
    assert any(f["code"] == "memory_low" for f in stats.failed_files)
