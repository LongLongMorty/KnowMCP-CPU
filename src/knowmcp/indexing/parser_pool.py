"""Subprocess-based file parsing with a per-file timeout.

Native parsers (pymupdf, openpyxl/xlrd, onnxruntime/lxml) can hang or segfault
on malformed input. Threads cannot be interrupted, so parsing is isolated in a
reusable process pool: a hung file is killed by recycling the pool, and a native
crash only costs that one file. Workers are reused (the OCR model loads once per
worker, not once per file) and recycled every N files to release memory.
"""

from __future__ import annotations

import multiprocessing as mp
import os
import threading
from collections.abc import Callable
from pathlib import Path
from typing import Any

from ..logging import get_logger

logger = get_logger(__name__)

# Per-process worker state (built once in the initializer).
_REGISTRY: Any = None


class ParseTimeout(RuntimeError):
    """The worker did not return the parsed blocks within the time budget."""


class ParseCrashed(RuntimeError):
    """The worker died (e.g. a native library segfaulted)."""


def _init_worker(cfg: dict) -> None:
    global _REGISTRY
    if cfg.get("low_priority"):
        from .cpu_priority import lower_process_priority

        lower_process_priority()
    if cfg.get("ocr_num_threads"):
        os.environ.setdefault("OMP_NUM_THREADS", str(cfg["ocr_num_threads"]))
    from ..config import OcrSettings
    from ..ocr import build_ocr
    from ..ocr.cache import CachingOcrEngine
    from ..parsers import ParserRegistry

    ocr = build_ocr(OcrSettings(**cfg["ocr"])) if cfg.get("ocr") else None
    cache_size = int(cfg.get("ocr_cache") or 0)
    if ocr is not None and cache_size > 0:
        try:
            ocr = CachingOcrEngine(
                ocr,
                db_path=Path(cfg["data_dir"]) / "ocr_cache.db",
                maxsize=cache_size,
            )
        except Exception:  # noqa: BLE001
            logger.debug("worker OCR cache init failed", exc_info=True)
    _REGISTRY = ParserRegistry(ocr=ocr, **cfg["parsers"])


def _parse_worker(path_str: str) -> list[dict]:
    path = Path(path_str)
    blocks = _REGISTRY.parser_for(path).parse(path)
    return [{"text": block.text, "metadata": block.metadata} for block in blocks]


class ParserPool:
    """A reusable ``multiprocessing`` pool that parses one file per task."""

    def __init__(
        self,
        cfg: dict,
        *,
        workers: int,
        max_tasks_per_child: int = 50,
        mp_context=None,
    ) -> None:
        self._cfg = cfg
        self._workers = max(1, workers)
        self._max_tasks = max(1, max_tasks_per_child)
        self._ctx = mp_context or mp.get_context("spawn")
        self._lock = threading.Lock()
        self._pool = None

    def _new_pool(self):
        return self._ctx.Pool(
            processes=self._workers,
            initializer=_init_worker,
            initargs=(self._cfg,),
            maxtasksperchild=self._max_tasks,
        )

    def _ensure(self):
        with self._lock:
            if self._pool is None:
                self._pool = self._new_pool()
            return self._pool

    def _recycle(self) -> None:
        with self._lock:
            pool, self._pool = self._pool, None
        if pool is not None:
            try:
                pool.terminate()
                pool.join()
            except Exception:  # noqa: BLE001
                logger.debug("parser pool terminate failed", exc_info=True)

    def parse_many(
        self,
        items: list[tuple[str, float]],
        progress: Callable[[int, int], None] | None = None,
    ) -> dict[str, tuple[str, Any]]:
        """Parse files, returning ``{path: (kind, payload)}``.

        ``kind`` is one of ``"ok"`` (payload = list of block dicts), ``"timeout"``
        or ``"error"`` (payload = message). Files are dispatched in windows of
        ``workers`` so a timeout/crash only forces a recycle of the current
        window, not the whole run. ``progress(done, total)`` is called after each
        file finishes, so the UI can show per-file progress during (slow) parsing.
        """
        outcomes: dict[str, tuple[str, Any]] = {}
        index = 0
        window = self._workers
        done = 0
        total = len(items)
        while index < len(items):
            batch = items[index : index + window]
            pool = self._ensure()
            handles = [
                (path, pool.apply_async(_parse_worker, (path,))) for path, _ in batch
            ]
            recycle = False
            for path, handle in handles:
                timeout = dict(batch)[path]
                try:
                    outcomes[path] = ("ok", handle.get(timeout=timeout))
                except mp.TimeoutError:
                    outcomes[path] = ("timeout", f"parse timed out after {timeout:.0f}s")
                    recycle = True
                except Exception as exc:  # noqa: BLE001  (worker crashed / pickling)
                    outcomes[path] = ("error", f"parser crashed: {exc}")
                    recycle = True
                done += 1
                if progress is not None:
                    progress(done, total)
            if recycle:
                self._recycle()
            index += window
        return outcomes

    def close(self) -> None:
        self._recycle()
