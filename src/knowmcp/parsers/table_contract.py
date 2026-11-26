"""Shared contract for table blocks.

Parsers render every table as Markdown and attach the same metadata keys;
chunking, facts, parent-child context and citation read those keys instead of
switching on a format-specific ``kind``.  Legacy blocks written before this
contract (``pdf_table`` / ``table`` / ``sheet``) remain readable.
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from typing import Any

from ..table_quality import STRUCTURED_TABLE_SOURCES, structured_quality

TABLE_KIND = "table"

# ``table`` is the new contract; the other values are legacy block kinds that
# still exist in indexes built before the contract was introduced.
LEGACY_TABLE_KINDS = frozenset({"pdf_table", "table", "sheet"})

# Table sources understood by the contract.  ``xls`` is the legacy binary
# Excel format; both Excel variants share the same rendering rules.
TABLE_SOURCES = frozenset(
    {"pdf", "pdf_scan", "docx", "xlsx", "xls", "html", "markdown", "csv"}
)


def is_table_metadata(metadata: dict[str, Any]) -> bool:
    """True when *metadata* describes a table block (new or legacy kind)."""
    return metadata.get("kind") in LEGACY_TABLE_KINDS


def markdown_cell(value: Any) -> str:
    """Render one cell for a Markdown table.

    Whitespace (including newlines inside a DOCX/Excel cell) is collapsed to a
    single space, and ``|`` is escaped so it cannot split the cell.  ``None``
    becomes an empty cell; numeric zero stays ``"0"``.
    """
    if value is None:
        return ""
    text = " ".join(str(value).split())
    return text.replace("|", r"\|")


def normalize_table(
    header: Sequence[Any], rows: Iterable[Sequence[Any]]
) -> tuple[list[str], list[list[str]]]:
    """Normalize a table to a rectangular shape.

    The widest row (or the header) decides the column count; shorter rows and
    the header are padded with empty cells.  Extra cells are preserved rather
    than dropped, so a ragged source table never loses values.
    """
    header_cells = [markdown_cell(cell) for cell in header]
    row_cells = [[markdown_cell(cell) for cell in row] for row in rows]

    n_cols = len(header_cells)
    for row in row_cells:
        n_cols = max(n_cols, len(row))
    if n_cols == 0:
        return [], []

    header_cells.extend([""] * (n_cols - len(header_cells)))
    normalized_rows = [
        row + [""] * (n_cols - len(row)) for row in row_cells
    ]
    return header_cells, normalized_rows


def markdown_header(header: Sequence[str]) -> str:
    """Markdown header row + separator row for already-normalized cells."""
    return "| " + " | ".join(header) + " |\n|" + "---|" * len(header)


def render_markdown_table(
    header: Sequence[Any], rows: Iterable[Sequence[Any]]
) -> tuple[str, str]:
    """Return ``(text, table_header)`` for a Markdown table.

    ``table_header`` is exactly the prefix of ``text`` expected by
    :meth:`ChunkSplitter._split_table`.  A table with no data rows renders the
    header and separator only.
    """
    if len(header) == 0:
        return "", ""
    normalized_header, normalized_rows = normalize_table(header, rows)
    if not normalized_header:
        return "", ""

    table_header = markdown_header(normalized_header)
    body = [
        "| " + " | ".join(row) + " |"
        for row in normalized_rows
    ]
    if not body:
        return table_header, table_header
    return "\n".join([table_header, *body]), table_header


def make_table_metadata(
    *,
    table_source: str,
    table_id: str,
    table_index: int,
    table_header: str,
    table_columns: int,
    table_rows: Sequence[int] | None = None,
    table_header_rows: int = 1,
    **extra: Any,
) -> dict[str, Any]:
    """Build the common metadata keys shared by every table parser."""
    metadata: dict[str, Any] = {
        "kind": TABLE_KIND,
        "table_source": table_source,
        "table_id": table_id,
        "table_index": int(table_index),
        "table_header": table_header,
        "table_header_rows": int(table_header_rows),
        "table_columns": int(table_columns),
    }
    if table_rows is not None:
        metadata["table_rows"] = [int(table_rows[0]), int(table_rows[1])]
    metadata.update(extra)
    # Formats that read the source grid directly need no reconstruction signal;
    # mark them ok so they are not treated as "unknown, therefore unchecked".
    if table_source in STRUCTURED_TABLE_SOURCES:
        metadata.setdefault("table_quality", structured_quality(table_source))
    return metadata


def table_row_range(*, start: int, count: int) -> list[int]:
    """Half-open ``[start, start + count)`` range for ``table_rows``."""
    return [int(start), int(start) + max(0, int(count))]
