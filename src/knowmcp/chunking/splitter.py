from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from ..parsers.base import TextBlock
from ..parsers.pdf_table_words import markdown_table_labels
from ..parsers.table_context import render_context_header
from ..parsers.table_contract import is_table_metadata


@dataclass(slots=True)
class SplitChunk:
    text: str
    metadata: dict[str, Any] = field(default_factory=dict)


class ChunkSplitter:
    """Splits text blocks into overlapping chunks on semantic boundaries.

    Long blocks are windowed with overlap, preferring to break on paragraph or
    line boundaries near the end of the window.
    """

    def __init__(
        self,
        chunk_size: int = 1200,
        chunk_overlap: int = 200,
        *,
        table_context_header: bool = True,
    ) -> None:
        if chunk_overlap >= chunk_size:
            raise ValueError("chunk_overlap must be smaller than chunk_size")
        self._chunk_size = chunk_size
        self._chunk_overlap = chunk_overlap
        self._table_context_header = table_context_header

    @property
    def chunk_size(self) -> int:
        return self._chunk_size

    @property
    def chunk_overlap(self) -> int:
        return self._chunk_overlap

    def split(self, blocks: list[TextBlock]) -> list[SplitChunk]:
        chunks: list[SplitChunk] = []
        for block in blocks:
            chunks.extend(self.split_block(block))
        return chunks

    def split_block(self, block: TextBlock) -> list[SplitChunk]:
        chunks = self._split_block(block)
        if is_table_metadata(block.metadata):
            # Labels of the rows/columns this chunk holds (a split table's
            # chunks each list only their own rows), surfaced in citations.
            for chunk in chunks:
                row_labels, col_labels = markdown_table_labels(chunk.text)
                chunk.metadata["row_labels"] = row_labels
                chunk.metadata["col_labels"] = col_labels
        return chunks

    def _split_block(self, block: TextBlock) -> list[SplitChunk]:
        text = block.text
        header = ""
        if self._table_context_header:
            context_header = render_context_header(block.metadata.get("table_context"))
            lead = block.metadata.get("table_lead", "")
            if context_header and lead:
                header = f"{lead}\n{context_header}"
            elif context_header:
                header = context_header
            elif lead:
                header = lead
        limit = self._effective_limit(block)
        if header:
            # Keep header + body within the configured chunk size.
            limit = max(limit - len(header) - 1, 64)

        table_header = block.metadata.get("table_header") or ""
        if table_header and len(text) > limit and text.startswith(table_header):
            return self._split_table(block, header, table_header, limit)

        if len(text) <= limit:
            metadata = dict(block.metadata)
            if header:
                metadata["context_header"] = header
                text = f"{header}\n{text}"
            return [SplitChunk(text=text, metadata=metadata)]

        chunks: list[SplitChunk] = []
        position = 0
        total = len(text)
        part = 0
        while position < total:
            end = min(position + limit, total)
            if end < total:
                end = self._find_break(text, position, end)
            piece = text[position:end].strip()
            if piece:
                metadata = dict(block.metadata)
                metadata["part"] = part
                if header:
                    metadata["context_header"] = header
                    piece = f"{header}\n{piece}"
                chunks.append(SplitChunk(text=piece, metadata=metadata))
                part += 1
            if end >= total:
                break
            position = max(end - self._chunk_overlap, position + 1)
        return chunks

    def _split_table(
        self, block: TextBlock, context: str, table_header: str, limit: int
    ) -> list[SplitChunk]:
        """Pack whole Markdown rows; every chunk repeats the column header.

        Rows are never cut and need no overlap: the repeated header carries the
        column meaning that a character window would lose.  A single row longer
        than the budget becomes its own chunk.
        """
        rows = [r for r in block.text[len(table_header):].split("\n") if r.strip()]
        budget = max(limit - len(table_header) - 1, 1)
        groups: list[list[str]] = []
        size = 0
        for row in rows:
            if groups and size + len(row) + 1 <= budget:
                groups[-1].append(row)
                size += len(row) + 1
            else:
                groups.append([row])
                size = len(row) + 1
        chunks: list[SplitChunk] = []
        base_row = int((block.metadata.get("table_rows") or [0])[0])
        first_row = 0
        row_groups = block.metadata.get("row_groups", [])
        for part, group in enumerate(groups):
            metadata = dict(block.metadata)
            metadata["part"] = part
            metadata["table_rows"] = [
                base_row + first_row,
                base_row + first_row + len(group),
            ]
            if row_groups:
                metadata["row_groups"] = row_groups[first_row : first_row + len(group)]
            first_row += len(group)
            piece = "\n".join([table_header, *group])
            if context:
                metadata["context_header"] = context
                piece = f"{context}\n{piece}"
            chunks.append(SplitChunk(text=piece, metadata=metadata))
        return chunks

    def _effective_limit(self, block: TextBlock) -> int:
        if block.metadata.get("kind") == "function":
            return self._chunk_size * 2
        return self._chunk_size

    def _find_break(self, text: str, start: int, end: int) -> int:
        window = max(self._chunk_size // 5, 1)
        lower = max(start + 1, end - window)
        paragraph = text.rfind("\n\n", lower, end)
        if paragraph > start:
            return paragraph + 2
        line = text.rfind("\n", lower, end)
        if line > start:
            return line + 1
        return end
