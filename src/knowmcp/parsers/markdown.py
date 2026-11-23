from __future__ import annotations

import re
from pathlib import Path

from ..models import ContentType
from .base import Parser, TextBlock, read_text
from .pdf_table_words import split_markdown_row
from .table_contract import make_table_metadata

_HEADING_RE = re.compile(r"^(#{1,6})\s+(.*?)\s*#*\s*$")
_FENCE_RE = re.compile(r"^\s*(```|~~~)")
_SEPARATOR_CELL = re.compile(r":?-{3,}:?")


def _is_pipe_line(line: str) -> bool:
    stripped = line.strip()
    return len(stripped) >= 2 and stripped.startswith("|") and stripped.endswith("|")


def _markdown_table_end(lines: list[str], start: int) -> int | None:
    """Exclusive end index of a Markdown table at *start*, or None.

    Requires a header row, a separator row, and at least one data row. Tables
    inside fenced code blocks never reach this helper.
    """
    if start + 2 >= len(lines):
        return None
    header = lines[start].strip()
    separator = lines[start + 1].strip()
    if not _is_pipe_line(header) or not _is_pipe_line(separator):
        return None

    header_cells = split_markdown_row(header)
    separator_cells = split_markdown_row(separator)
    if not header_cells or len(header_cells) != len(separator_cells):
        return None
    if not all(_SEPARATOR_CELL.fullmatch(cell) for cell in separator_cells):
        return None

    end = start + 2
    while end < len(lines) and _is_pipe_line(lines[end]):
        end += 1
    return end if end > start + 2 else None


class MarkdownParser(Parser):
    content_type = ContentType.MARKDOWN
    extensions = frozenset({".md", ".markdown", ".mdx"})

    def parse(self, path: Path) -> list[TextBlock]:
        return self.parse_string(read_text(path))

    def parse_string(
        self, raw: str, *, table_source: str = "markdown"
    ) -> list[TextBlock]:
        raw = self._strip_front_matter(raw)
        lines = raw.splitlines()

        blocks: list[TextBlock] = []
        breadcrumb: list[tuple[int, str]] = []
        buffer: list[str] = []
        buffer_start = 1
        in_fence = False
        table_index = 0

        def flush(end_line: int) -> None:
            nonlocal buffer
            text = "\n".join(buffer).strip()
            if text:
                blocks.append(
                    TextBlock(
                        text=text,
                        metadata={
                            "heading": breadcrumb[-1][1] if breadcrumb else None,
                            "breadcrumb": [title for _, title in breadcrumb],
                            "start_line": buffer_start,
                            "end_line": end_line,
                        },
                    )
                )
            buffer = []

        def table_block(start: int, end: int) -> TextBlock:
            header_line = lines[start].strip()
            separator_line = lines[start + 1].strip()
            data_lines = [line.strip() for line in lines[start + 2 : end]]
            header_cells = split_markdown_row(header_line)
            table_header = f"{header_line}\n{separator_line}"
            if table_source == "html" and data_lines and not any(header_cells):
                # markdownify renders a <table> without <th> as an empty header
                # followed by all rows; promote the first row so the table keeps
                # usable column labels and facts.
                header_line = data_lines.pop(0)
                header_cells = split_markdown_row(header_line)
                table_header = f"{header_line}\n{separator_line}"
            text = "\n".join([table_header, *data_lines])
            metadata = make_table_metadata(
                table_source=table_source,
                table_id=f"{table_source}:table:{table_index}",
                table_index=table_index,
                table_header=table_header,
                table_columns=len(header_cells),
                table_rows=[0, len(data_lines)],
                heading=breadcrumb[-1][1] if breadcrumb else None,
                breadcrumb=[title for _, title in breadcrumb],
                start_line=start + 1,
                end_line=end,
            )
            if breadcrumb:
                metadata["table_lead"] = " > ".join(
                    title for _, title in breadcrumb
                )[:200]
            return TextBlock(text=text, metadata=metadata)

        index = 0
        while index < len(lines):
            number = index + 1
            line = lines[index]

            if _FENCE_RE.match(line):
                in_fence = not in_fence
                if not buffer:
                    buffer_start = number
                buffer.append(line)
                index += 1
                continue

            if not in_fence:
                table_end = _markdown_table_end(lines, index)
                if table_end is not None:
                    flush(number - 1)
                    blocks.append(table_block(index, table_end))
                    table_index += 1
                    index = table_end
                    buffer_start = index + 1
                    continue

            match = None if in_fence else _HEADING_RE.match(line)
            if match:
                flush(number - 1)
                level = len(match.group(1))
                title = match.group(2).strip()
                while breadcrumb and breadcrumb[-1][0] >= level:
                    breadcrumb.pop()
                breadcrumb.append((level, title))
                buffer_start = number
                buffer.append(line)
            else:
                if not buffer:
                    buffer_start = number
                buffer.append(line)
            index += 1

        flush(len(lines))
        return blocks

    @staticmethod
    def _strip_front_matter(raw: str) -> str:
        if not raw.startswith("---"):
            return raw
        parts = raw.split("\n")
        for index in range(1, len(parts)):
            if parts[index].strip() in {"---", "..."}:
                return "\n".join(parts[index + 1 :])
        return raw
