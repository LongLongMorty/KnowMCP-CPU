from __future__ import annotations

import re
from pathlib import Path
from typing import Any

from ..logging import get_logger
from ..models import ContentType
from .base import Parser, TextBlock, read_text
from .markdown import MarkdownParser

logger = get_logger(__name__)

_HTML_EXTENSIONS = frozenset({".html", ".htm", ".xhtml"})
_BLOCK_TAGS = (
    "h1", "h2", "h3", "h4", "h5", "h6",
    "p", "li", "pre", "blockquote", "figcaption", "dd", "dt",
)
_DROP_TAGS = ("script", "style", "noscript", "nav", "footer", "header", "aside", "svg", "form")
_HEADING_LEVELS = {"h1": 1, "h2": 2, "h3": 3, "h4": 4, "h5": 5, "h6": 6}


class HtmlParser(Parser):
    """HTML parser backed by BeautifulSoup.

    Preferred path: convert the cleaned HTML to **Markdown** (structure-preserving:
    headings/lists/tables/code/links) and reuse `MarkdownParser` for chunking.
    Falls back to a plain DOM text extraction when `markdownify` is unavailable
    or disabled, and to a regex extraction when BeautifulSoup is missing.
    """

    content_type = ContentType.WEB
    extensions = _HTML_EXTENSIONS

    def __init__(self, html_to_markdown: bool = True) -> None:
        self._html_to_markdown = html_to_markdown
        self._markdown = MarkdownParser()

    def parse(self, path: Path) -> list[TextBlock]:
        return self.parse_string(read_text(path), source=str(path))

    def parse_string(self, html: str, *, source: str = "") -> list[TextBlock]:
        try:
            from bs4 import BeautifulSoup
        except ImportError:
            return self._fallback(html, source)

        soup = BeautifulSoup(html, "html.parser")
        for tag in soup(_DROP_TAGS):
            tag.decompose()

        title = soup.title.get_text(strip=True) if soup.title else None
        root: Any = soup.body or soup

        if self._html_to_markdown:
            blocks = self._via_markdown(root, title, source)
            if blocks:
                return blocks
        return self._blocks_from_dom(root, title, source)

    def _via_markdown(self, root, title: str | None, source: str) -> list[TextBlock]:
        try:
            import markdownify
        except ImportError:
            return []
        try:
            markdown = markdownify.markdownify(str(root), heading_style="ATX")
        except Exception as exc:  # noqa: BLE001
            logger.debug("html→markdown failed: %s", exc)
            return []
        if not markdown or not markdown.strip():
            return []
        blocks = self._markdown.parse_string(markdown, table_source="html")
        for block in blocks:
            block.metadata.setdefault("kind", "web")
            if title is not None:
                block.metadata.setdefault("title", title)
            block.metadata.setdefault("url", source)
        return blocks

    def _blocks_from_dom(self, root, title: str | None, source: str) -> list[TextBlock]:
        blocks: list[TextBlock] = []
        breadcrumb: list[tuple[int, str]] = []
        for element in root.find_all(list(_BLOCK_TAGS) + list(_HEADING_LEVELS)):
            name = element.name
            text = element.get_text(" ", strip=True)
            if not text:
                continue
            if name in _HEADING_LEVELS:
                level = _HEADING_LEVELS[name]
                while breadcrumb and breadcrumb[-1][0] >= level:
                    breadcrumb.pop()
                breadcrumb.append((level, text))
                heading = text
            else:
                heading = breadcrumb[-1][1] if breadcrumb else None
            blocks.append(
                TextBlock(
                    text=text,
                    metadata={
                        "kind": "web",
                        "heading": heading,
                        "breadcrumb": [t for _, t in breadcrumb],
                        "title": title,
                        "url": source,
                    },
                )
            )
        if not blocks:
            text = root.get_text("\n", strip=True)
            if text:
                blocks.append(
                    TextBlock(text=text, metadata={"kind": "web", "title": title, "url": source})
                )
        return blocks

    def _fallback(self, html: str, source: str) -> list[TextBlock]:
        for tag in _DROP_TAGS:
            html = re.sub(rf"<{tag}[\s\S]*?</{tag}>", " ", html, flags=re.IGNORECASE)
        title_match = re.search(r"<title[^>]*>(.*?)</title>", html, flags=re.IGNORECASE | re.DOTALL)
        title = re.sub(r"\s+", " ", title_match.group(1)).strip() if title_match else None
        text = re.sub(r"<[^>]+>", " ", html)
        text = re.sub(r"&nbsp;", " ", text)
        text = re.sub(r"[ \t]+", " ", text)
        paragraphs = [p.strip() for p in re.split(r"\n\s*\n", text) if p.strip()]
        if not paragraphs:
            return []
        return [
            TextBlock(text=paragraph, metadata={"kind": "web", "title": title, "url": source})
            for paragraph in paragraphs
        ]
