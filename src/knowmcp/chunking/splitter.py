from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from ..parsers.base import TextBlock


@dataclass(slots=True)
class SplitChunk:
    text: str
    metadata: dict[str, Any] = field(default_factory=dict)


class ChunkSplitter:
    """Splits text blocks into overlapping chunks on semantic boundaries.

    Long blocks are windowed with overlap, preferring to break on paragraph or
    line boundaries near the end of the window.
    """

    def __init__(self, chunk_size: int = 1200, chunk_overlap: int = 200) -> None:
        if chunk_overlap >= chunk_size:
            raise ValueError("chunk_overlap must be smaller than chunk_size")
        self._chunk_size = chunk_size
        self._chunk_overlap = chunk_overlap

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
        text = block.text
        limit = self._effective_limit(block)
        if len(text) <= limit:
            return [SplitChunk(text=text, metadata=dict(block.metadata))]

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
                chunks.append(SplitChunk(text=piece, metadata=metadata))
                part += 1
            if end >= total:
                break
            position = max(end - self._chunk_overlap, position + 1)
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
