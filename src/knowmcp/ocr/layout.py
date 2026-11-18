"""Turn OCR lines into rows using their boxes, and drop junk lines first.

Screenshot/scanned tables come out of OCR as a flat list of detected lines in
detection order, so a row's label and its numeric cells are not adjacent. When
the engine reports boxes we cluster lines by vertical centre and order each row
left-to-right, which recovers "one row = one business line" (the same idea as
the native-text word-row reconstruction). Without boxes we keep plain lines.
"""

from __future__ import annotations

from collections.abc import Sequence

from ..logging import get_logger
from .base import OcrLine

logger = get_logger(__name__)


def _has_content(text: str) -> bool:
    # ``str.isalnum`` is True for CJK characters too; punctuation/symbol-only
    # lines are decorative noise (rules, bullets, brackets split off by OCR).
    return any(ch.isalnum() for ch in text)


def filter_lines(
    lines: Sequence[OcrLine],
    *,
    min_confidence: float = 0.5,
    drop_symbol_only: bool = True,
) -> tuple[list[OcrLine], int]:
    """Drop low-confidence and symbol-only lines; returns (kept, dropped)."""
    kept: list[OcrLine] = []
    dropped = 0
    for line in lines:
        text = line.text.strip()
        if not text:
            continue
        if min_confidence > 0 and 0 < line.score < min_confidence:
            dropped += 1
            continue
        if drop_symbol_only and not _has_content(text):
            dropped += 1
            continue
        kept.append(line)
    return kept, dropped


def reconstruct_rows(lines: Sequence[OcrLine], *, y_tol_ratio: float = 0.5) -> list[str]:
    """Cluster lines into visual rows (top-to-bottom, left-to-right).

    Falls back to one line per item when the engine reports no boxes.
    """
    if not lines:
        return []
    if not any(line.has_geometry for line in lines):
        return [line.text.strip() for line in lines if line.text.strip()]

    heights = sorted(h for h in (line.height for line in lines) if h > 0)
    tolerance = (heights[len(heights) // 2] * y_tol_ratio) if heights else 3.0
    tolerance = max(tolerance, 1.0)

    ordered = sorted(lines, key=lambda line: (line.center_y, line.left))
    rows: list[dict] = []
    for line in ordered:
        y = line.center_y
        if rows and y - rows[-1]["y"] <= tolerance:
            row = rows[-1]
            row["lines"].append(line)
            row["y"] = (row["y"] * (len(row["lines"]) - 1) + y) / len(row["lines"])
        else:
            rows.append({"y": y, "lines": [line]})
    return [
        "  ".join(item.text.strip() for item in sorted(row["lines"], key=lambda line: line.left))
        for row in rows
    ]
