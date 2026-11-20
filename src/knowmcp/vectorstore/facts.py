"""Cell-level facts derived from pdf_table chunks.

A pdf_table chunk is a Markdown table (optionally preceded by a context
header line): column header, separator, data rows.  ``metadata["table_rows"]``
gives the rows' position in the source table, so a fact keeps its row index
within the whole table, not just the chunk.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

from ..parsers.pdf_table_words import is_amount, table_cells

_UNESCAPED_PIPE = re.compile(r"(?<!\\)\|")


@dataclass(slots=True)
class Fact:
    chunk_id: str
    page: int | None
    table_index: int | None
    row_index: int
    row_label: str
    col_index: int
    col_label: str
    value_text: str
    value_num: float | None
    unit: str | None


def _split_row(line: str) -> list[str]:
    parts = _UNESCAPED_PIPE.split(line.strip())
    return [p.strip().replace(r"\|", "|") for p in parts[1:-1]]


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
    if metadata.get("kind") != "pdf_table":
        return []
    lines = [ln for ln in text.split("\n") if ln.strip().startswith("|")]
    if len(lines) < 3:  # header + separator + at least one row
        return []
    header = _split_row(lines[0])
    rows = [_split_row(ln) for ln in lines[2:]]
    table_rows = metadata.get("table_rows") or [0, len(rows)]
    first_row = int(table_rows[0])
    unit = (metadata.get("table_context") or {}).get("unit")
    return [
        Fact(
            chunk_id=chunk_id,
            page=metadata.get("page"),
            table_index=metadata.get("table_index"),
            row_index=first_row + row_idx,
            row_label=row_label,
            col_index=col_idx,
            col_label=col_label,
            value_text=value,
            value_num=parse_number(value),
            unit=unit,
        )
        for row_idx, col_idx, row_label, col_label, value in table_cells(header, rows)
    ]
