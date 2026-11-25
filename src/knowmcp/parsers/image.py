from __future__ import annotations

from pathlib import Path

from ..logging import get_logger
from ..models import ContentType
from ..ocr.base import OcrEngine
from ..ocr.grid import parse_grid
from ..ocr.layout import filter_lines, reconstruct_rows
from ..table_quality import quality_from_grid, unknown_quality
from .base import Parser, TextBlock, image_worth_ocr
from .table_context import annotate_durations, extract_table_context, looks_like_table

logger = get_logger(__name__)

IMAGE_EXTENSIONS = frozenset(
    {".png", ".jpg", ".jpeg", ".bmp", ".tif", ".tiff", ".webp"}
)


class ImageParser(Parser):
    """OCR text out of standalone images (screenshots, scans, charts)."""

    content_type = ContentType.IMAGE
    extensions = IMAGE_EXTENSIONS

    def __init__(
        self,
        ocr: OcrEngine | None = None,
        max_pixels: int = 16_000_000,
        max_aspect_ratio: float = 8.0,
        min_confidence: float = 0.5,
        layout_rows: bool = True,
    ) -> None:
        self._ocr = ocr
        self._max_pixels = max_pixels
        self._max_aspect_ratio = max_aspect_ratio
        self._min_confidence = min_confidence
        self._layout_rows = layout_rows

    def parse(self, path: Path) -> list[TextBlock]:
        if self._ocr is None:
            return []
        if not self._worth_ocr(path):
            logger.warning("Skipping OCR for %s: image too large or too thin", path)
            return []
        try:
            lines = self._ocr.image_to_lines(path.read_bytes())
        except Exception as exc:  # noqa: BLE001
            logger.warning("OCR failed for %s: %s", path, exc)
            return []
        kept, _dropped = filter_lines(lines, min_confidence=self._min_confidence)
        rows = (
            reconstruct_rows(kept)
            if self._layout_rows
            else [line.text.strip() for line in kept if line.text.strip()]
        )
        text = annotate_durations("\n".join(rows).strip())
        if not text:
            return []
        metadata: dict = {"kind": "image", "ocr": self._ocr.name}
        context = extract_table_context(text)
        if context is not None:
            metadata["table_context"] = context.to_dict()
        try:
            grid = parse_grid(kept, image_path=path, merge=True)
        except Exception as exc:  # noqa: BLE001
            logger.debug("Table grid recovery failed for %s: %s", path, exc)
            grid = None
        if grid is not None and grid.n_rows <= 200 and grid.n_cols <= 30:
            metadata["table_grid"] = grid.to_dict(path.stem, path.name)
            if grid.bbox is not None:
                metadata["table_bbox"] = [round(value, 1) for value in grid.bbox]
            if grid.image_size is not None:
                metadata["image_size"] = [
                    int(grid.image_size[0]),
                    int(grid.image_size[1]),
                ]
        elif looks_like_table(text):
            # A table-like image whose grid could not be recovered: say so
            # instead of leaving no quality signal at all.
            metadata["table_quality"] = quality_from_grid({})
        else:
            metadata["table_quality"] = unknown_quality("image", "no_table_detected")
        return [TextBlock(text=text, metadata=metadata)]

    def _worth_ocr(self, path: Path) -> bool:
        try:
            from PIL import Image

            with Image.open(path) as image:
                width, height = image.size
        except Exception:  # noqa: BLE001
            return True
        # No lower pixel bound: a standalone image the user added on purpose
        # should still be OCR'd even if small. Only oversized / sliver images
        # are skipped.
        return image_worth_ocr(
            width,
            height,
            min_pixels=0,
            max_pixels=self._max_pixels,
            max_aspect_ratio=self._max_aspect_ratio,
        )
