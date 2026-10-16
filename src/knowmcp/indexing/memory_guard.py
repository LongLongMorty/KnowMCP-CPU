"""Memory guard: reject indexing batches when system RAM is too full."""

import logging

logger = logging.getLogger(__name__)

_warned_missing = False


def check_memory(threshold_percent: float, context: str = "") -> None:
    """Raise MemoryError if system memory usage exceeds threshold.

    Args:
        threshold_percent: Reject when RAM usage > this % (0 disables the check).
        context: Description of the current operation (logged on failure).

    Raises:
        MemoryError: When memory usage > threshold and threshold > 0.
    """
    if threshold_percent <= 0:
        return
    try:
        import psutil
    except ImportError:
        global _warned_missing
        if not _warned_missing:
            _warned_missing = True
            logger.warning(
                "psutil is not installed: the memory guard is inactive. "
                "Run `pip install psutil` to enable it."
            )
        return
    vm = psutil.virtual_memory()
    if vm.percent > threshold_percent:
        msg = (
            f"Memory usage {vm.percent:.1f}% > {threshold_percent:.0f}% threshold "
            f"({_fmt_bytes(vm.used)}/{_fmt_bytes(vm.total)} used). "
            "Set KNOWMCP_INDEXING__MEMORY_THRESHOLD_PERCENT=0 to disable this check."
        )
        if context:
            msg = f"{context}: {msg}"
        logger.error(msg)
        raise MemoryError(msg)


def _fmt_bytes(n: int) -> str:
    """Format bytes as human-readable."""
    for unit in ["B", "KB", "MB", "GB"]:
        if n < 1024:
            return f"{n:.1f}{unit}"
        n /= 1024
    return f"{n:.1f}TB"
