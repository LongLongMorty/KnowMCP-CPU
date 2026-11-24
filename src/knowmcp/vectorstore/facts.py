"""Cell-level facts derived from table chunks.

A table chunk is a Markdown table (optionally preceded by a context header
line): column header, separator, data rows.  ``metadata["table_rows"]`` gives
the rows' position in the source table, so a fact keeps its row index within
the whole table, not just the chunk.  Legacy ``pdf_table`` chunks are accepted
through :func:`is_table_metadata`.
"""

from __future__ import annotations

from dataclasses import dataclass

from ..parsers.pdf_table_words import is_amount, parse_markdown_table, table_cells
from ..parsers.table_contract import is_table_metadata


@dataclass(slots=True)
class Fact:
    chunk_id: str
    page: int | None
    table_index: int | None
    table_id: str | None
    table_source: str | None
    sheet: str | None
    table_quality: dict | None
    row_index: int
    row_label: str
    col_index: int
    col_label: str
    value_text: str
    value_num: float | None
    unit: str | None


def parse_number(text: str) -> float | None:
    """Numeric value of an amount cell; ``(1,234)`` is negative, ``%`` kept as-is."""
    if not is_amount(text):
        return None
    token = text.replace(" ", "").replace(",", "").replace("，", "")
    token = token.replace("−", "-")
    negative = token[:1] in "(（" and token[-1:] in ")）"
    token = token.strip("()（）").rstrip("%")
    try:
        value = float(token)
    except ValueError:
        return None
    return -value if negative else value


def facts_from_chunk(chunk_id: str, text: str, metadata: dict) -> list[Fact]:
    if not is_table_metadata(metadata):
        return []
    parsed = parse_markdown_table(text)
    if parsed is None:
        return []
    header, rows = parsed
    table_rows = metadata.get("table_rows") or [0, len(rows)]
    first_row = int(table_rows[0])
    row_groups = metadata.get("row_groups", [])
    unit = (metadata.get("table_context") or {}).get("unit")
    quality = metadata.get("table_quality")
    if not isinstance(quality, dict):
        quality = None
    return [
        Fact(
            chunk_id=chunk_id,
            page=metadata.get("page"),
            table_index=metadata.get("table_index"),
            table_id=metadata.get("table_id"),
            table_source=metadata.get("table_source"),
            sheet=metadata.get("sheet"),
            table_quality=quality,
            row_index=first_row + row_idx,
            row_label=_with_group(row_label, row_idx, row_groups),
            col_index=col_idx,
            col_label=col_label,
            value_text=value,
            value_num=parse_number(value),
            unit=unit,
        )
        for row_idx, col_idx, row_label, col_label, value in table_cells(header, rows)
    ]


def _with_group(label: str, row_idx: int, groups: list[str]) -> str:
    """Label prefixed with its group (e.g. "累计折旧/本期计提")."""
    if row_idx >= len(groups) or not groups[row_idx]:
        return label
    return f"{groups[row_idx]}/{label}" if label else groups[row_idx]
