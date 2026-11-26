"""Render a recovered OCR table grid as a Markdown table.

Scan pages have no text layer, so the grid is all we know about the table.
Rowspan/colspan are expanded to a rectangular matrix (every covered position
gets the value) because Markdown has no merged cells and facts lookup needs a
value in each row/column position.
"""

from __future__ import annotations

import re

from ..ocr.base import OcrLine
from ..ocr.grid import TableGrid
from .table_contract import render_markdown_table

_NUMBER = re.compile(r"^[(（]?[-+−]?[\d,，]+(?:\.\d+)?[)）]?%?$")
_YEAR = re.compile(r"^(?:19|20)\d{2}(?:年)?$")


def _amounts(text: str) -> int:
    return sum(
        1
        for token in text.split()
        if _NUMBER.match(token) and not _YEAR.match(token)
    )


def _group_rows(lines: list[OcrLine]) -> list[list[OcrLine]]:
    """Visual rows: OCR boxes on the same line, left to right."""
    ordered = sorted(lines, key=lambda line: (line.center_y, line.box[0]))
    heights = sorted(line.height for line in ordered if line.height > 0)
    tolerance = max(3.0, (heights[len(heights) // 2] if heights else 0.0) * 0.5)
    rows: list[list[OcrLine]] = []
    for line in ordered:
        if rows:
            center = sum(item.center_y for item in rows[-1]) / len(rows[-1])
            if abs(line.center_y - center) <= tolerance:
                rows[-1].append(line)
                continue
        rows.append([line])
    return rows


def _row_text(row: list[OcrLine]) -> str:
    return " ".join(
        line.text.strip() for line in sorted(row, key=lambda line: line.box[0])
        if line.text.strip()
    )


def trim_scan_lines(lines: list[OcrLine]) -> list[OcrLine] | None:
    """Keep the table region: header row through the last value row.

    A scan page also holds the company name, statement title and signatures.
    Clustering all of them turns the title into column headers.  A data row has
    at least two value tokens; the row just above the first one is the header,
    and the last data row ends the region.
    """
    rows = _group_rows(lines)
    texts = [_row_text(row) for row in rows]
    data = [index for index, text in enumerate(texts) if _amounts(text) >= 2]
    if len(data) < 2:
        return None
    start = data[0]
    # Section labels ("流动资产：", "一、经营活动...") sit between the column
    # header and the first data row.  The header is the nearest row above with
    # three or more cells; walk up over the one-cell label rows.
    for index in range(start - 1, max(-1, start - 4), -1):
        if len(rows[index]) >= 3:
            start = index
            break
    region = rows[start : data[-1] + 1]
    # A one-cell row inside the region is a section label ("流动资产："), not
    # a column; keeping it makes the grid add a phantom left column.
    region = [row for index, row in enumerate(region) if index == 0 or len(row) >= 2]
    kept = [line for row in region for line in row]
    return kept if len(kept) >= 3 else None


def dense_rows(grid: TableGrid) -> list[list[str]]:
    """Grid values expanded to ``n_rows x n_cols``, spans filled in."""
    matrix = [["" for _ in range(grid.n_cols)] for _ in range(grid.n_rows)]
    for cell in grid.cells:
        for row_offset in range(cell.rowspan):
            for col_offset in range(cell.colspan):
                row = cell.r + row_offset
                col = cell.c + col_offset
                if row < grid.n_rows and col < grid.n_cols:
                    matrix[row][col] = cell.value
    return matrix


def header_row_count(grid: TableGrid) -> int:
    """Rows to treat as header: up to the first row with a real value.

    ``parse_grid`` can fold the first data row into the header (a label plus an
    amount looks like a header).  A row with a non-year number outside the label
    column is data.  At least one header row is kept because Markdown needs one.
    """
    matrix = dense_rows(grid)
    for index, row in enumerate(matrix):
        for col in range(1, grid.n_cols):
            token = row[col].replace(" ", "")
            if _NUMBER.match(token) and not _YEAR.match(token):
                return max(1, index)
    fallback = grid.header_rows or 1
    return max(1, min(fallback, grid.n_rows - 1))


def render_grid_markdown(grid: TableGrid) -> tuple[str, str] | None:
    """Return ``(markdown, table_header)`` or ``None`` when unusable.

    The header ends at the first data row (see :func:`header_row_count`),
    flattened per column with duplicates removed.  One body row must remain.
    """
    if grid.n_cols < 2 or grid.n_rows < 2:
        return None
    header_rows = header_row_count(grid)
    if header_rows >= grid.n_rows:
        header_rows = grid.n_rows - 1
    matrix = dense_rows(grid)
    header: list[str] = []
    for col in range(grid.n_cols):
        parts: list[str] = []
        for row in range(header_rows):
            value = matrix[row][col].strip()
            if value and value not in parts:
                parts.append(value)
        header.append(" ".join(parts))
    text, table_header = render_markdown_table(header, matrix[header_rows:])
    if not text or not table_header:
        return None
    return text, table_header
