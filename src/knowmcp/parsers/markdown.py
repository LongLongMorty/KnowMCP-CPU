from __future__ import annotations

import re
from pathlib import Path

from ..models import ContentType
from .base import Parser, TextBlock, read_text

_HEADING_RE = re.compile(r"^(#{1,6})\s+(.*?)\s*#*\s*$")
_FENCE_RE = re.compile(r"^\s*(```|~~~)")


class MarkdownParser(Parser):
    content_type = ContentType.MARKDOWN
    extensions = frozenset({".md", ".markdown", ".mdx"})

    def parse(self, path: Path) -> list[TextBlock]:
        return self.parse_string(read_text(path))

    def parse_string(self, raw: str) -> list[TextBlock]:
        raw = self._strip_front_matter(raw)
        lines = raw.splitlines()

        blocks: list[TextBlock] = []
        breadcrumb: list[tuple[int, str]] = []
        buffer: list[str] = []
        buffer_start = 1
        in_fence = False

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

        for number, line in enumerate(lines, start=1):
            if _FENCE_RE.match(line):
                in_fence = not in_fence
                buffer.append(line)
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
