"""Heuristic table-grid recovery from OCR lines.

Three strategies, tried in order:

1. **shaded cells** — coloured/shaded blocks (UI screenshots, designed tables):
   connected components give the cell spans directly.
2. **rule lines** — bordered tables: detect horizontal/vertical rules and use
   the regions between them as cells.
3. **box clustering** — borderless tables (cards, schedules): cluster OCR line
   centres into rows and columns, then infer full-width merges.

The result is a logical grid (row/column/span/value) that the structure
evaluator and future table chunkers can consume.
"""

from __future__ import annotations

import re
import unicodedata
from collections import defaultdict
from collections.abc import Sequence
from dataclasses import dataclass, field
from pathlib import Path
from statistics import median

from .base import OcrLine


@dataclass(slots=True)
class GridCell:
    r: int
    c: int
    value: str
    rowspan: int = 1
    colspan: int = 1


@dataclass(slots=True)
class TableGrid:
    n_rows: int
    n_cols: int
    header_rows: int = 0
    header_cols: int = 0
    cells: list[GridCell] = field(default_factory=list)
    confidence: float = 1.0
    coverage: float = 1.0
    strategy: str = ""
    profile: str = "general"
    needs_review: bool = False
    # Diagnostic only: grid rows / OCR text bands.  It does NOT enter
    # ``confidence`` because multi-line cards look the same as merged rows.
    row_density: float = 0.0
    # Table region in original-image pixels (x0, y0, x1, y1), plus the image
    # size so a client can crop or draw the region without opening the file.
    bbox: tuple[float, float, float, float] | None = None
    image_size: tuple[int, int] | None = None

    def to_dict(self, table_id: str, file: str) -> dict:
        payload: dict = {
            "table_id": table_id,
            "file": file,
            "n_rows": self.n_rows,
            "n_cols": self.n_cols,
            "header_rows": self.header_rows,
            "header_cols": self.header_cols,
            "confidence": round(self.confidence, 3),
            "coverage": round(self.coverage, 3),
            "strategy": self.strategy,
            "profile": self.profile,
            "needs_review": self.needs_review,
            "row_density": round(self.row_density, 3),
            "cells": [
                {
                    "r": cell.r,
                    "c": cell.c,
                    "value": cell.value,
                    "rowspan": cell.rowspan,
                    "colspan": cell.colspan,
                }
                for cell in self.cells
            ],
        }
        if self.bbox is not None:
            payload["bbox"] = [round(value, 1) for value in self.bbox]
        if self.image_size is not None:
            payload["image_size"] = [int(self.image_size[0]), int(self.image_size[1])]
        return payload


def _scale_lines(lines: Sequence[OcrLine], scale: float) -> list[OcrLine]:
    if scale == 1:
        return list(lines)
    return [
        OcrLine(
            text=line.text,
            box=(
                line.box[0] / scale,
                line.box[1] / scale,
                line.box[2] / scale,
                line.box[3] / scale,
            ),
            score=line.score,
        )
        for line in lines
    ]


def _unique(values: Sequence[float], tolerance: float = 3.0) -> list[float]:
    ordered = sorted(values)
    merged: list[float] = []
    for value in ordered:
        if merged and value - merged[-1] <= tolerance:
            merged[-1] = (merged[-1] + value) / 2
        else:
            merged.append(value)
    return merged


def _cluster(values: Sequence[float], tolerance: float) -> list[float]:
    ordered = sorted(values)
    groups: list[list[float]] = []
    for value in ordered:
        if groups and value - groups[-1][-1] <= tolerance:
            groups[-1].append(value)
        else:
            groups.append([value])
    return [sum(group) / len(group) for group in groups]


_TIME_RE = re.compile(r"\d{1,2}[:：]\d{2}")


def _group_rows(lines: Sequence[OcrLine], tolerance: float | None = None) -> list[list[OcrLine]]:
    """Cluster OCR lines into visual rows by vertical centre."""
    positioned = [line for line in lines if line.has_geometry and line.text.strip()]
    if not positioned:
        return []
    if tolerance is None:
        heights = [line.height for line in positioned if line.height > 0]
        tolerance = max((median(heights) if heights else 10.0) * 1.2, 10.0)
    ordered = sorted(positioned, key=lambda line: line.center_y)
    groups: list[list[OcrLine]] = []
    for line in ordered:
        if groups and line.center_y - groups[-1][-1].center_y <= tolerance:
            groups[-1].append(line)
        else:
            groups.append([line])
    return groups


def _distinct_centres(lines: Sequence[OcrLine], tolerance: float = 20.0) -> list[float]:
    """Distinct x centres of a row, merging near-duplicate boxes."""
    centres: list[float] = []
    for line in sorted(lines, key=lambda item: (item.box[0] + item.box[2]) / 2):
        value = (line.box[0] + line.box[2]) / 2
        if centres and value - centres[-1] <= tolerance:
            centres[-1] = (centres[-1] + value) / 2
        else:
            centres.append(value)
    return centres


def _header_group(groups: Sequence[Sequence[OcrLine]]) -> list[OcrLine] | None:
    """Pick the row with the most distinct columns; ties prefer the top row."""
    if not groups:
        return None
    return list(
        max(
            groups,
            key=lambda group: (
                len(_distinct_centres(group)),
                -group[0].center_y,
            ),
        )
    )


def _cell_key(value: str | None) -> str:
    text = unicodedata.normalize("NFKC", value or "")
    return re.sub(r"\s+", "", text).casefold()


def _index_of(bounds: Sequence[float], value: float) -> int:
    if value < bounds[0]:
        return 0
    if value >= bounds[-1]:
        return len(bounds) - 2
    for index in range(len(bounds) - 1):
        if bounds[index] <= value < bounds[index + 1]:
            return index
    return len(bounds) - 2


def _dense_cells(
    lines: Sequence[OcrLine], xs: Sequence[float], ys: Sequence[float]
) -> dict[tuple[int, int], list[OcrLine]]:
    buckets: dict[tuple[int, int], list[OcrLine]] = defaultdict(list)
    for line in lines:
        if not line.has_geometry:
            continue
        cx = (line.box[0] + line.box[2]) / 2
        cy = (line.box[1] + line.box[3]) / 2
        if not (xs[0] <= cx <= xs[-1] and ys[0] <= cy <= ys[-1]):
            continue
        buckets[(_index_of(ys, cy), _index_of(xs, cx))].append(line)
    return buckets


def _join(lines: Sequence[OcrLine]) -> str:
    ordered = sorted(lines, key=lambda line: (line.box[1], line.box[0]))
    return "\n".join(line.text.strip() for line in ordered if line.text.strip())


def _header_rows(
    values: list[list[str | None]], max_rows: int = 3, *, budget: bool = False
) -> int:
    # A header row with long year labels followed by a numeric row (020).
    if budget and len(values) > 1:
        first = [value for value in values[0] if value and value.strip()]
        second = [value for value in values[1] if value and value.strip()]
        first_numeric = sum(
            1 for value in first if re.fullmatch(r"[\d,.\-]+", value.strip())
        )
        second_numeric = sum(
            1 for value in second if re.fullmatch(r"[\d,.\-]+", value.strip())
        )
        if len(first) >= 3 and first_numeric < 2 and second_numeric >= 2:
            return 1

    count = 0
    for row in values[:max_rows]:
        filled = [value for value in row if value and value.strip()]
        if len(filled) < 2:
            break
        if any(
            max(len(part.strip()) for part in value.splitlines()) > 12
            for value in filled
        ):
            break
        if all(value.replace(",", "").replace(".", "").isdigit() for value in filled):
            break
        count += 1
    return count


def _header_cols(values: list[list[str | None]], *, budget: bool = False) -> int:
    if not values or not values[0]:
        return 0
    first = [row[0] for row in values if row[0] and row[0].strip()]
    if len(first) < 2:
        return 0
    time_like = sum(1 for value in first if ":" in value or "：" in value)
    short = sum(1 for value in first if len(value) <= 10)
    if time_like >= 2 or short >= max(2, len(first) * 0.7):
        return 1
    if budget:
        # Label column + numeric value column (020's budget rows).
        numeric_second = sum(
            1 for row in values[1:]
            if len(row) > 1 and row[1] and re.fullmatch(r"[\d,.\-]+", row[1].strip())
        )
        text_first = sum(
            1 for row in values[1:]
            if row[0] and re.search(r"[A-Za-z\u4e00-\u9fff]", row[0])
        )
        return 1 if numeric_second >= 2 and text_first >= 2 else 0
    return 0


def _drop_unit_row(values: list[list[str | None]]) -> list[list[str | None]]:
    """Drop a title + unit row such as ``Program 1.1 ... | $'000 | S'000``.

    When OCR groups the unit row together with the title and the first data
    row (020: ``Program 1.1 ... / Revenue from Government``), keep the last
    line of the first cell as the data-row label instead of deleting the whole
    row.  A single-line title row is still dropped.
    """
    for index in range(1, min(3, len(values))):
        data = [value for value in values[index][1:] if value and value.strip()]
        if not data:
            continue
        unit_like = sum(
            1 for value in data
            if re.fullmatch(r"[A-Za-z$￥€£]?'?0+", value.strip())
        )
        if unit_like >= len(data) * 0.8 and values[index][0] and len(values[index][0]) > 10:
            lines = [
                line.strip()
                for line in values[index][0].splitlines()
                if line.strip()
            ]
            if len(lines) >= 2:
                row = [lines[-1]] + [None] * (len(values[index]) - 1)
                return values[:index] + [row] + values[index + 1:]
            return values[:index] + values[index + 1:]
    return values


def _drop_year_row(values: list[list[str | None]]) -> list[list[str | None]]:
    """Drop a sub-header of year labels before a numeric row (020 staffing)."""
    for index in range(1, len(values) - 1):
        data = [value for value in values[index][1:] if value and value.strip()]
        if not data:
            continue
        if not all(re.fullmatch(r"20\d{2}([-–]\d{2})?", value.strip()) for value in data):
            continue
        following = [
            value for value in values[index + 1][1:] if value and value.strip()
        ]
        if any(re.fullmatch(r"[\d,.\-]+", value.strip()) for value in following):
            return values[:index] + values[index + 1:]
    return values


def _time_like_column(values: list[list[str | None]], header_cols: int) -> bool:
    if header_cols <= 0 or not values:
        return False
    count = sum(
        1 for row in values
        if row[0] and re.search(r"\d{1,2}[:：]\d{2}", row[0])
    )
    return count >= 2


def _merge_section_rows(
    values: list[list[str | None]], header_rows: int, header_cols: int
) -> list[list[str | None]]:
    """Collapse schedule sub-rows between full-width section rows.

    010's 14:00-17:30 slot is OCR'd as three visual rows (two cards plus the
    time labels); the lunch/dinner/review rows span every column and delimit
    the logical rows.
    """
    def is_full(row: list[str | None]) -> bool:
        # At this stage a full-width row still has one value (the OCR box is
        # centred), so detect the offset single data cell, not duplicated text.
        data = [
            (c, value) for c, value in enumerate(row)
            if c >= header_cols and value and value.strip()
        ]
        return len(data) == 1 and data[0][0] != header_cols

    # Only schedule-like tables with real section breaks (lunch/dinner rows)
    # are collapsed; a plain time column with no breaks is left alone.
    if sum(1 for row in values[header_rows:] if is_full(row)) < 2:
        return values

    merged: list[list[str | None]] = []
    run: list[list[str | None]] = []

    def flush() -> None:
        if not run:
            return
        row = []
        for c in range(len(values[0])):
            parts = [item[c] for item in run if item[c] and item[c].strip()]
            row.append("\n".join(parts) if parts else None)
        merged.append(row)
        run.clear()

    for r, row in enumerate(values):
        if r < header_rows:
            merged.append(row)
        elif is_full(row):
            flush()
            merged.append(row)
        else:
            run.append(row)
    flush()
    return merged


def _full_width_merge(
    grid: TableGrid, values: list[list[str | None]]
) -> TableGrid:
    """A single data cell offset from the first data column spans the row."""
    if grid.header_cols <= 0:
        return grid
    by_row: dict[int, list[GridCell]] = defaultdict(list)
    for cell in grid.cells:
        by_row[cell.r].append(cell)
    merged: list[GridCell] = []
    for r in range(grid.n_rows):
        row = by_row.get(r, [])
        data = [cell for cell in row if cell.c >= grid.header_cols]
        if r >= grid.header_rows and len(data) == 1 and data[0].c != grid.header_cols:
            data[0].c = grid.header_cols
            data[0].colspan = grid.n_cols - grid.header_cols
        merged.extend(row)
    grid.cells = merged
    return grid


def _grid_from_values(
    values: list[list[str | None]], *, header_rows: int, header_cols: int,
    merge: bool, full_width: bool = False,
) -> TableGrid:
    cells: list[GridCell] = []
    for r, row in enumerate(values):
        for c, value in enumerate(row):
            if value and value.strip():
                cells.append(GridCell(r=r, c=c, value=value.strip()))
    grid = TableGrid(
        n_rows=len(values),
        n_cols=len(values[0]) if values else 0,
        header_rows=header_rows,
        header_cols=header_cols,
        cells=cells,
    )
    return _full_width_merge(grid, values) if merge and full_width else grid


def _image_arrays(image_path: Path):
    import numpy as np
    from PIL import Image

    arr = np.asarray(Image.open(image_path).convert("RGB"))
    dark = arr.max(axis=2) < 120
    white = arr.min(axis=2) > 235
    return arr, dark, white


def _shaded_grid(
    lines: Sequence[OcrLine], image_path: Path, *, merge: bool = True,
    budget: bool = False,
) -> tuple[TableGrid, float] | None:
    try:
        import numpy as np
        from scipy import ndimage
    except ImportError:
        return None
    arr, dark, white = _image_arrays(image_path)
    colored = ~dark & ~white
    labels, _count = ndimage.label(colored)
    # A noisy scan can contain tens of thousands of tiny coloured components.
    # Counting sizes once and using find_objects avoids one full-image np.where
    # per component (051.jpg: 29k components, previously ~35 minutes).
    sizes = np.bincount(labels.ravel())
    indices = np.flatnonzero(sizes >= 200)
    indices = indices[indices != 0]
    if len(indices) < 3:
        return None
    objects = ndimage.find_objects(labels)
    boxes: list[tuple[int, int, int, int]] = []
    for index in indices:
        slices = objects[index - 1]
        if slices is None:
            continue
        y_slice, x_slice = slices
        boxes.append(
            (
                int(x_slice.start),
                int(y_slice.start),
                int(x_slice.stop - 1),
                int(y_slice.stop - 1),
            )
        )
    if len(boxes) < 3:
        return None
    table_height = max(box[3] for box in boxes) - min(box[1] for box in boxes)
    table_width = max(box[2] for box in boxes) - min(box[0] for box in boxes)
    median_height = median(box[3] - box[1] for box in boxes)
    median_width = median(box[2] - box[0] for box in boxes)
    # Column shading spans the whole table; it is not a cell grid.
    if median_height > table_height * 0.5 or median_width > table_width * 0.5:
        return None
    # The shaded regions should cover most of the table, otherwise the table
    # is mostly white cells and the components are only decorative bands.
    area_ratio = sum(
        (box[2] - box[0]) * (box[3] - box[1]) for box in boxes
    ) / max(table_width * table_height, 1)
    if area_ratio < 0.6:
        return None

    xs = _unique([value for box in boxes for value in (box[0], box[2])])
    ys = _unique([value for box in boxes for value in (box[1], box[3])])
    if len(xs) < 2 or len(ys) < 2:
        return None
    # Many small cards produce hundreds of edges; that is not a cell grid.
    if len(xs) > 30 or len(ys) > 40:
        return None
    n_cells = (len(xs) - 1) * (len(ys) - 1)
    if len(boxes) < max(8, 0.15 * n_cells):
        return None

    values = [[None] * (len(xs) - 1) for _ in range(len(ys) - 1)]
    cells: list[GridCell] = []
    if merge:
        assigned: dict[tuple[int, int, int, int], list[OcrLine]] = defaultdict(list)
        loose: list[OcrLine] = []
        for line in lines:
            if not line.has_geometry:
                loose.append(line)
                continue
            cx = (line.box[0] + line.box[2]) / 2
            cy = (line.box[1] + line.box[3]) / 2
            hit = next(
                (box for box in boxes if box[0] <= cx <= box[2] and box[1] <= cy <= box[3]),
                None,
            )
            if hit is None:
                loose.append(line)
            else:
                assigned[hit].append(line)
        for (x0, y0, x1, y1), group in assigned.items():
            r0 = max(_index_of(ys, y0), 0)
            r1 = min(_index_of(ys, y1), len(ys) - 2)
            c0 = max(_index_of(xs, x0), 0)
            c1 = min(_index_of(xs, x1), len(xs) - 2)
            text = _join(group)
            if not text:
                continue
            cells.append(GridCell(r=r0, c=c0, value=text,
                                  rowspan=r1 - r0 + 1, colspan=c1 - c0 + 1))
            values[r0][c0] = text
        buckets = _dense_cells(loose, xs, ys)
    else:
        buckets = _dense_cells(lines, xs, ys)

    for (r, c), group in buckets.items():
        text = _join(group)
        if not text or values[r][c]:
            continue
        values[r][c] = text
        cells.append(GridCell(r=r, c=c, value=text))

    header_rows = _header_rows(values, budget=budget)
    grid = TableGrid(
        n_rows=len(ys) - 1,
        n_cols=len(xs) - 1,
        header_rows=header_rows,
        header_cols=0,
        cells=cells,
    )
    coverage = sum(len(group) for group in buckets.values())
    if merge:
        coverage += sum(len(group) for group in assigned.values())
    return grid, coverage / max(len(lines), 1)


def _rule_grid(
    lines: Sequence[OcrLine], image_path: Path, *, merge: bool,
    budget: bool = False, full_width: bool = False,
) -> tuple[TableGrid, float] | None:
    try:
        import cv2
        import numpy as np
    except ImportError:
        return None
    image = cv2.imread(str(image_path), cv2.IMREAD_GRAYSCALE)
    if image is None:
        return None
    height, width = image.shape
    # 220 keeps light-grey rules that Otsu drops on mostly-white tables.
    binary = (image < 220).astype("uint8") * 255
    horizontal = cv2.morphologyEx(
        binary, cv2.MORPH_OPEN,
        cv2.getStructuringElement(cv2.MORPH_RECT, (max(10, width // 60), 1)),
    )
    vertical = cv2.morphologyEx(
        binary, cv2.MORPH_OPEN,
        cv2.getStructuringElement(cv2.MORPH_RECT, (1, max(10, height // 60))),
    )

    def positions(mask, axis: int, threshold: float) -> list[float]:
        projection = (mask > 0).sum(axis=axis)
        indices = np.where(projection > threshold)[0]
        groups: list[list[int]] = []
        for index in indices:
            if groups and index - groups[-1][-1] <= 2:
                groups[-1].append(index)
            else:
                groups.append([index])
        return [float(sum(group) / len(group)) for group in groups]

    xs = positions(vertical, 0, height * 0.2)
    ys = positions(horizontal, 1, width * 0.2)
    if len(xs) < 2 or len(ys) < 2:
        return None
    # Text strokes / card borders can look like rules; a real table has a
    # bounded number of rows/columns.
    if len(xs) > 40 or len(ys) > 60:
        return None

    buckets = _dense_cells(lines, xs, ys)
    values = [[None] * (len(xs) - 1) for _ in range(len(ys) - 1)]
    for (r, c), group in buckets.items():
        values[r][c] = _join(group)
    header_rows = _header_rows(values, budget=budget)
    grid = _grid_from_values(
        values,
        header_rows=header_rows,
        header_cols=_header_cols(values, budget=budget),
        merge=merge,
        full_width=full_width,
    )
    coverage = sum(len(group) for group in buckets.values()) / max(len(lines), 1)
    return grid, coverage


def _box_grid(
    lines: Sequence[OcrLine],
    *,
    merge: bool,
    profile: str = "general",
    row_tolerance: float | None = None,
) -> TableGrid | None:
    budget = profile == "budget"
    schedule = profile == "schedule"
    positioned = [line for line in lines if line.has_geometry and line.text.strip()]
    if len(positioned) < 2:
        return None
    row_groups = _group_rows(positioned, tolerance=row_tolerance)

    # Columns: the first row with >= 3 boxes is the header; otherwise cluster.
    header_row = next((group for group in row_groups if len(group) >= 3), None)
    if header_row is not None:
        centres = _cluster([(line.box[0] + line.box[2]) / 2 for line in header_row], 20)
    else:
        widths = [line.box[2] - line.box[0] for line in positioned if line.box[2] > line.box[0]]
        centres = _cluster(
            [(line.box[0] + line.box[2]) / 2 for line in positioned],
            max((median(widths) if widths else 20.0) * 0.8, 15.0),
        )
    if len(centres) < 2:
        return None
    # Add a left-hand label/time column when text sits well left of the first column.
    left = min(line.box[0] for line in positioned)
    if centres[0] - left > 40:
        centres.insert(0, (left + centres[0]) / 2)
    centres.sort()

    boundaries = [min(left, centres[0]) - 1]
    for left_c, right_c in zip(centres, centres[1:], strict=False):
        boundaries.append((left_c + right_c) / 2)
    boundaries.append(centres[-1] + 1)

    values = [[None] * len(centres) for _ in row_groups]
    for r, group in enumerate(row_groups):
        for line in group:
            cx = (line.box[0] + line.box[2]) / 2
            c = min(_index_of(boundaries, cx), len(centres) - 1)
            values[r][c] = (
                f"{values[r][c]}\n{line.text.strip()}" if values[r][c] else line.text.strip()
            )
    if budget:
        values = _drop_unit_row(values)
        values = _drop_year_row(values)
    header_rows = _header_rows(values, budget=budget)
    header_cols = _header_cols(values, budget=budget)
    if schedule and _time_like_column(values, header_cols):
        values = _merge_section_rows(values, header_rows, header_cols)
    return _grid_from_values(
        values,
        header_rows=header_rows,
        header_cols=header_cols,
        merge=merge,
        full_width=schedule,
    )


def _anchor_grid(
    lines: Sequence[OcrLine], *, merge: bool = True
) -> tuple[TableGrid, float] | None:
    """Grid from a header row and repeated first-column time anchors.

    This targets schedules whose rule lines are too light to detect: the
    header's distinct x centres define columns, and lines like
    ``第一节 (8:00-8:45)`` define rows.  It returns None unless at least two
    time anchors exist, so ordinary tables keep using box/rule/shaded.
    """
    positioned = [line for line in lines if line.has_geometry and line.text.strip()]
    if len(positioned) < 4:
        return None
    groups = _group_rows(positioned)
    header = _header_group(groups)
    if header is None:
        return None
    centres = _distinct_centres(header)
    if len(centres) < 3:
        return None

    header_top = header[0].center_y
    header_bottom = header[-1].center_y
    first_col_right = (centres[0] + centres[1]) / 2
    anchors = [
        line for line in positioned
        if line.box[0] < first_col_right
        and line.center_y > header_bottom
        and _TIME_RE.search(line.text)
    ]
    anchors.sort(key=lambda line: line.center_y)
    if len(anchors) < 2:
        return None

    # If the time labels sit left of the first header centre, add a label
    # column (020/010 style); 028's header already contains 时间.
    header_left = min(line.box[0] for line in header)
    if centres[0] - header_left > 60:
        left = min(line.box[0] for line in positioned)
        if centres[0] - left > 60:
            centres.insert(0, (left + centres[0]) / 2)

    row_centres = [header[0].center_y] + [line.center_y for line in anchors]
    values: list[list[str]] = [["" for _ in centres] for _ in row_centres]
    assigned = 0
    for line in positioned:
        if line.center_y < header_top - 5:
            continue
        cx = (line.box[0] + line.box[2]) / 2
        column = min(range(len(centres)), key=lambda index: abs(centres[index] - cx))
        row = min(
            range(len(row_centres)),
            key=lambda index: abs(row_centres[index] - line.center_y),
        )
        text = line.text.strip()
        values[row][column] = (
            f"{values[row][column]}\n{text}" if values[row][column] else text
        )
        assigned += 1

    cells: list[GridCell] = []
    for column, value in enumerate(values[0]):
        if value.strip():
            cells.append(GridCell(r=0, c=column, value=value.strip()))

    for column in range(len(centres)):
        row = 1
        while row < len(values):
            value = values[row][column].strip()
            if not value:
                row += 1
                continue
            span = 1
            if merge:
                key = _cell_key(value)
                while (
                    row + span < len(values)
                    and _cell_key(values[row + span][column]) == key
                ):
                    span += 1
            cells.append(GridCell(r=row, c=column, value=value, rowspan=span))
            row += span

    grid = TableGrid(
        n_rows=len(values),
        n_cols=len(centres),
        header_rows=1,
        header_cols=1,
        cells=cells,
    )
    total = sum(1 for line in positioned if line.center_y >= header_top - 5)
    return grid, assigned / max(total, 1)


def _usable(grid: TableGrid, coverage: float) -> bool:
    """Reject degenerate grids (one cell in a 8x7 frame) before falling back."""
    if coverage < 0.8:
        return False
    total = max(grid.n_rows * grid.n_cols, 1)
    return len(grid.cells) >= max(3, 0.05 * total)


def _dim_agreement(a: TableGrid, b: TableGrid) -> float:
    rows = min(a.n_rows, b.n_rows) / max(a.n_rows, b.n_rows)
    cols = min(a.n_cols, b.n_cols) / max(a.n_cols, b.n_cols)
    return rows * cols


def ocr_row_count(lines: Sequence[OcrLine], *, factor: float = 0.8) -> int:
    """Count visual text bands (diagnostic for merged-row detection)."""
    positioned = [line for line in lines if line.has_geometry and line.text.strip()]
    if not positioned:
        return 0
    heights = [line.height for line in positioned if line.height > 0]
    tolerance = max((median(heights) if heights else 10.0) * factor, 6.0)
    ordered = sorted(positioned, key=lambda line: line.center_y)
    count = 1
    previous = ordered[0].center_y
    for line in ordered[1:]:
        if line.center_y - previous > tolerance:
            count += 1
        previous = line.center_y
    return count


def _header_fill(grid: TableGrid) -> float:
    if grid.header_rows <= 0 or grid.n_cols <= 0:
        return 0.0
    filled = sum(
        1 for cell in grid.cells
        if cell.r < grid.header_rows and cell.value.strip()
    )
    return filled / (grid.header_rows * grid.n_cols)


PROFILES = ("general", "budget", "schedule")


def parse_grid(
    lines: Sequence[OcrLine],
    image_path: Path | None = None,
    *,
    scale: float = 1,
    merge: bool = True,
    profile: str = "general",
    row_tolerance: float | None = None,
) -> TableGrid | None:
    """Recover a logical table grid from OCR lines.

    ``image_path`` enables the shaded/rule strategies; without it (or when they
    do not fit) box clustering is used.  ``scale`` maps OCR boxes back to the
    original image when OCR ran on an upscaled copy.

    ``profile`` controls the table-specific heuristics: ``general`` (default)
    only uses general geometry; ``budget`` enables the title/unit/year/header
    rules; ``schedule`` enables time-column section and full-width merges.

    The returned grid carries a conservative ``confidence`` (the weakest of
    OCR coverage, header fill and strategy agreement) and ``needs_review``.
    """
    if profile not in PROFILES:
        raise ValueError(f"unknown profile: {profile}")
    if not lines:
        return None
    scaled = _scale_lines(lines, scale)
    budget = profile == "budget"
    schedule = profile == "schedule"
    box = _box_grid(
        scaled, merge=merge, profile=profile, row_tolerance=row_tolerance
    )
    anchor = _anchor_grid(scaled, merge=merge) if image_path is not None else None

    chosen: TableGrid | None = None
    strategy = ""
    coverage = 1.0
    if image_path is not None:
        shaded = _shaded_grid(scaled, image_path, merge=merge, budget=budget)
        if shaded is not None and _usable(shaded[0], shaded[1]):
            chosen, strategy, coverage = shaded[0], "shaded", shaded[1]
    if chosen is None and image_path is not None:
        ruled = _rule_grid(
            scaled, image_path, merge=merge, budget=budget, full_width=schedule
        )
        rule_ok = ruled is not None and _usable(ruled[0], ruled[1])
        anchor_ok = anchor is not None and _usable(anchor[0], anchor[1])
        # A rule/box disagreement is the signal that the rule lines are
        # incomplete.  Only then prefer the anchor grid, and only when it adds
        # both rows and columns; 010's box grid is already correct.
        if (
            anchor_ok
            and rule_ok
            and box is not None
            and anchor[0].n_rows > ruled[0].n_rows
            and anchor[0].n_cols > ruled[0].n_cols
            and _dim_agreement(ruled[0], box) < 0.7
        ):
            chosen, strategy, coverage = anchor[0], "anchor", anchor[1]
        elif rule_ok:
            chosen, strategy, coverage = ruled[0], "rule", ruled[1]
    if chosen is None:
        if box is None:
            return None
        chosen, strategy, coverage = box, "box", 1.0

    agreement = 1.0 if strategy == "box" or box is None else _dim_agreement(chosen, box)
    header = _header_fill(chosen) if chosen.header_rows else 0.3
    chosen.confidence = max(0.0, min(1.0, min(coverage, header, agreement)))
    chosen.coverage = coverage
    chosen.strategy = strategy
    chosen.profile = profile
    chosen.needs_review = chosen.confidence < 0.75
    bands = ocr_row_count(scaled)
    chosen.row_density = (
        min(chosen.n_rows, bands) / max(chosen.n_rows, bands) if bands else 0.0
    )
    boxes = [line.box for line in scaled if line.has_geometry]
    if boxes:
        chosen.bbox = (
            min(box[0] for box in boxes),
            min(box[1] for box in boxes),
            max(box[2] for box in boxes),
            max(box[3] for box in boxes),
        )
    if image_path is not None:
        try:
            from PIL import Image

            with Image.open(image_path) as image:
                chosen.image_size = image.size
        except Exception:  # noqa: BLE001
            chosen.image_size = None
    return chosen
