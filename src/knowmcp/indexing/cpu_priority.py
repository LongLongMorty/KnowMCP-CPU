"""Lower the process CPU priority while indexing.

On a CPU-only box the embedding pass uses every core; without this the host's
IDE/browser stutter for the whole build. Lowering the process priority lets the
OS hand cycles to foreground apps on demand while still using all cores when the
machine is idle (priority only matters under contention).

- Windows: ``SetPriorityClass(BELOW_NORMAL_PRIORITY_CLASS)``.
- POSIX: ``setpriority`` to a higher nice value.

No third-party dependency (``psutil`` is not required).
"""

from __future__ import annotations

import os
import sys
import threading
from contextlib import contextmanager

from ..logging import get_logger

logger = get_logger(__name__)

_IS_WINDOWS = sys.platform == "win32"

# Windows priority classes (bit flags — not numerically ordered).
_BELOW_NORMAL_PRIORITY_CLASS = 0x00004000
# POSIX nice: higher value = lower priority.
_LOW_NICE = 10

_lock = threading.Lock()
_refcount = 0
_saved: int | None = None


def _kernel32():
    import ctypes

    k = ctypes.windll.kernel32
    k.GetCurrentProcess.restype = ctypes.c_void_p
    k.GetPriorityClass.argtypes = [ctypes.c_void_p]
    k.GetPriorityClass.restype = ctypes.c_uint
    k.SetPriorityClass.argtypes = [ctypes.c_void_p, ctypes.c_uint]
    k.SetPriorityClass.restype = ctypes.c_int
    return k


def get_process_priority() -> int | None:
    """Current priority (Windows class / POSIX nice), or None if unsupported."""
    try:
        if _IS_WINDOWS:
            k = _kernel32()
            return int(k.GetPriorityClass(k.GetCurrentProcess()))
        return int(os.getpriority(os.PRIO_PROCESS, 0))
    except Exception:  # noqa: BLE001
        return None


def _set_process_priority(value: int) -> bool:
    try:
        if _IS_WINDOWS:
            k = _kernel32()
            return bool(k.SetPriorityClass(k.GetCurrentProcess(), value))
        os.setpriority(os.PRIO_PROCESS, 0, value)
        return True
    except Exception:  # noqa: BLE001
        return False


def low_priority_value() -> int:
    return _BELOW_NORMAL_PRIORITY_CLASS if _IS_WINDOWS else _LOW_NICE


def lower_process_priority() -> bool:
    """Drop this process to a low CPU priority. Returns True on success."""
    if get_process_priority() is None:
        return False
    return _set_process_priority(low_priority_value())


def restore_process_priority(value: int | None) -> bool:
    """Best-effort restore. Raising priority back may need privilege on POSIX."""
    if value is None:
        return False
    return _set_process_priority(value)


@contextmanager
def indexing_priority(enabled: bool):
    """Lower priority for the duration of an indexing run, then restore it.

    Reference-counted so concurrent indexing runs (different collections) only
    restore once the last one finishes. No-op when disabled or unsupported.
    """
    global _refcount, _saved
    if not enabled:
        yield
        return
    with _lock:
        _refcount += 1
        if _refcount == 1:
            _saved = get_process_priority()
            if _saved is not None:
                if _set_process_priority(low_priority_value()):
                    logger.debug("CPU priority lowered for indexing")
                else:
                    _saved = None
    try:
        yield
    finally:
        with _lock:
            _refcount = max(0, _refcount - 1)
            if _refcount == 0 and _saved is not None:
                restore_process_priority(_saved)
                _saved = None
