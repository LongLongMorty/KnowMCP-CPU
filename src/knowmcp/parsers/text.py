from __future__ import annotations

from pathlib import Path

from ..models import ContentType
from .base import Parser, TextBlock, iter_text_lines


class TextParser(Parser):
    content_type = ContentType.TEXT
    extensions = frozenset({".txt", ".text", ".rst", ".log", ".csv", ".tsv"})

    def parse(self, path: Path) -> list[TextBlock]:
        blocks: list[TextBlock] = []
        buffer: list[str] = []
        start_line = 1
        line_no = 0

        def flush(end_line: int) -> None:
            nonlocal buffer
            text = "\n".join(buffer).strip()
            if text:
                blocks.append(
                    TextBlock(
                        text=text,
                        metadata={"start_line": start_line, "end_line": end_line},
                    )
                )
            buffer = []

        for line_no, line in enumerate(iter_text_lines(path), start=1):
            if line.strip() == "":
                flush(line_no - 1)
                start_line = line_no + 1
            else:
                if not buffer:
                    start_line = line_no
                buffer.append(line)
        flush(line_no)
        return blocks
