"""Size CPU-bound defaults (parse workers, OCR / embedding threads) to the host.

Settings left at 0 mean "auto" and are filled in here from the machine's
physical core count and RAM; explicit values are never changed. The rules are
tuned for a 4-6 core laptop (e.g. 11th-gen i5, 16GB) without regressing the
24-core dev box, which keeps the old 4 workers:

- parse workers = physical cores // 2, clamped to 1..4; 1 below 12GB RAM
  (each worker holds its own parser + OCR model and in-flight pages);
- OCR threads per worker = physical cores // workers (RapidOCR's own default is
  every core in *each* worker, which oversubscribes the CPU);
- embedding threads = physical cores (the embed phase runs after parsing).
"""

from __future__ import annotations

import os

from .config import Settings
from .logging import get_logger

logger = get_logger(__name__)

_LOW_RAM_BYTES = 12 * 1024**3
_MAX_AUTO_WORKERS = 4


def detect_hardware() -> dict:
    """Physical/logical core counts and total RAM (``None`` when unknown)."""
    logical = os.cpu_count() or 1
    physical = None
    total_ram = None
    try:
        import psutil

        logical = psutil.cpu_count() or logical
        physical = psutil.cpu_count(logical=False)
        total_ram = int(psutil.virtual_memory().total)
    except Exception:  # noqa: BLE001  (psutil missing or unsupported platform)
        logger.debug("psutil hardware probe failed", exc_info=True)
    return {
        "physical_cores": physical or max(1, logical // 2),
        "logical_cores": logical,
        "total_ram_bytes": total_ram,
    }


def resolve_resources(settings: Settings, hardware: dict | None = None) -> dict:
    """Fill auto (0) worker/thread settings in place; return the effective values.

    Idempotent: once resolved, the values are non-zero and left alone.
    """
    hw = hardware or detect_hardware()
    cores = max(1, int(hw["physical_cores"]))
    ram = hw.get("total_ram_bytes")
    auto: list[str] = []

    indexing = settings.indexing
    if indexing.max_workers <= 0:
        workers = min(_MAX_AUTO_WORKERS, max(1, cores // 2))
        if ram is not None and ram < _LOW_RAM_BYTES:
            workers = 1
        indexing.max_workers = workers
        auto.append("indexing.max_workers")
    if settings.ocr.num_threads <= 0:
        settings.ocr.num_threads = max(1, cores // indexing.max_workers)
        auto.append("ocr.num_threads")
    embedding = settings.embedding
    if embedding.num_threads <= 0:
        embedding.num_threads = cores
        auto.append("embedding.num_threads")
    if embedding.n_threads <= 0:
        embedding.n_threads = cores
        auto.append("embedding.n_threads")

    effective = {
        "physical_cores": cores,
        "logical_cores": hw.get("logical_cores"),
        "total_ram_gb": round(ram / 1024**3, 1) if ram else None,
        "max_workers": indexing.max_workers,
        "ocr_threads": settings.ocr.num_threads,
        "embedding_threads": embedding.num_threads,
        "llama_threads": embedding.n_threads,
        "auto": auto,
    }
    if auto:
        logger.info(
            "Auto-sized for %d physical cores / %s GB RAM: workers=%d, OCR threads=%d, "
            "embedding threads=%d (set the KNOWMCP_* value explicitly to override)",
            cores, effective["total_ram_gb"], indexing.max_workers,
            settings.ocr.num_threads, embedding.num_threads,
        )
    return effective
