from __future__ import annotations

from pathlib import Path

from ..logging import get_logger
from ..models import ContentType
from ..ocr.base import OcrEngine
from .base import Parser, TextBlock

logger = get_logger(__name__)

IMAGE_EXTENSIONS = frozenset(
    {".png", ".jpg", ".jpeg", ".bmp", ".tif", ".tiff", ".webp"}
)


class ImageParser(Parser):
    """OCR text out of standalone images (screenshots, scans, charts)."""

    content_type = ContentType.IMAGE
    extensions = IMAGE_EXTENSIONS

    def __init__(self, ocr: OcrEngine | None = None, max_pixels: int = 16_000_000) -> None:
        self._ocr = ocr
        self._max_pixels = max_pixels

    def parse(self, path: Path) -> list[TextBlock]:
        if self._ocr is None:
            return []
        if self._too_large(path):
            logger.warning("Skipping OCR for %s: image too large", path)
            return []
        try:
            text = self._ocr.image_to_text(path.read_bytes()).strip()
        except Exception as exc:  # noqa: BLE001
            logger.warning("OCR failed for %s: %s", path, exc)
            return []
        if not text:
            return []
        return [
            TextBlock(
                text=text,
                metadata={"kind": "image", "ocr": self._ocr.name},
            )
        ]

    def _too_large(self, path: Path) -> bool:
        try:
            from PIL import Image

            with Image.open(path) as image:
                width, height = image.size
            return width * height > self._max_pixels
        except Exception:  # noqa: BLE001
            return False
