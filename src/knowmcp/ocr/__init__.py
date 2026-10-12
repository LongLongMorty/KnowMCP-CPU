from __future__ import annotations

from ..config import OcrSettings
from ..logging import get_logger
from .base import OcrEngine

__all__ = ["OcrEngine", "build_ocr"]

logger = get_logger(__name__)


def build_ocr(settings: OcrSettings) -> OcrEngine | None:
    """Build the configured OCR engine, or None when disabled/unavailable."""
    if not settings.enabled:
        return None
    provider = settings.provider.lower()
    if provider in {"none", "off", "disabled"}:
        return None
    if provider in {"rapidocr", "rapid"}:
        from .rapidocr import RapidOcrEngine

        engine: OcrEngine = RapidOcrEngine(
            lang=settings.lang,
            num_threads=settings.num_threads,
            angle_cls=settings.angle_cls,
        )
    else:
        logger.warning("Unknown OCR provider '%s'; OCR disabled", settings.provider)
        return None
    if not engine.available:
        logger.warning(
            "OCR provider '%s' is not installed; OCR disabled. "
            "Install with: pip install rapidocr-onnxruntime",
            provider,
        )
        return None
    return engine
