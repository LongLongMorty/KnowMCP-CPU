from __future__ import annotations

from pathlib import Path

from ..models import ContentType
from ..ocr.base import OcrEngine
from .base import Parser
from .code import CodeParser
from .document import DocumentParser
from .html import HtmlParser
from .image import ImageParser
from .markdown import MarkdownParser
from .office_legacy import LegacyOfficeParser, find_soffice
from .spreadsheet import SpreadsheetParser
from .text import TextParser

# Extensions that should never be treated as text. Formats we can parse
# (images, docx/pptx/xlsx/xls, legacy doc/ppt via LibreOffice) are NOT listed.
BINARY_EXTENSIONS = frozenset(
    {
        ".gif", ".ico", ".svg",
        ".zip", ".gz", ".tar", ".7z", ".rar", ".bz2", ".xz",
        ".exe", ".dll", ".so", ".dylib", ".bin", ".obj", ".o", ".a", ".lib",
        ".pyc", ".pyo", ".class", ".jar", ".war",
        ".mp3", ".mp4", ".avi", ".mov", ".wav", ".flac", ".mkv",
        ".woff", ".woff2", ".ttf", ".otf", ".eot",
        ".sqlite", ".db", ".lock",
    }
)


class ParserRegistry:
    def __init__(
        self,
        parsers: list[Parser] | None = None,
        *,
        ocr: OcrEngine | None = None,
        ocr_min_chars: int = 20,
        pdf_dpi: int = 150,
        embedded_images: bool = True,
        embedded_images_min_page_chars: int = 100,
        min_image_pixels: int = 40_000,
        max_image_pixels: int = 16_000_000,
        max_image_aspect_ratio: float = 8.0,
        spreadsheet_rows_per_block: int = 40,
        spreadsheet_max_blocks: int = 0,
        office_enabled: bool = True,
        office_soffice: str = "",
        office_timeout: float = 120.0,
        html_to_markdown: bool = True,
    ) -> None:
        document = DocumentParser(
            ocr=ocr,
            ocr_min_chars=ocr_min_chars,
            pdf_dpi=pdf_dpi,
            embedded_images=embedded_images,
            embedded_images_min_page_chars=embedded_images_min_page_chars,
            min_image_pixels=min_image_pixels,
            max_image_pixels=max_image_pixels,
            max_image_aspect_ratio=max_image_aspect_ratio,
        )
        self._parsers = parsers or [
            MarkdownParser(),
            HtmlParser(html_to_markdown=html_to_markdown),
            document,
            SpreadsheetParser(
                rows_per_block=spreadsheet_rows_per_block,
                max_blocks=spreadsheet_max_blocks,
            ),
            LegacyOfficeParser(
                soffice=find_soffice(office_soffice),
                delegate=document,
                timeout=office_timeout,
                enabled=office_enabled,
            ),
            ImageParser(
                ocr=ocr,
                max_pixels=max_image_pixels,
                max_aspect_ratio=max_image_aspect_ratio,
            ),
            CodeParser(),
            TextParser(),
        ]
        self._fallback = TextParser()
        self._by_extension: dict[str, Parser] = {}
        for parser in self._parsers:
            for extension in parser.extensions:
                self._by_extension[extension] = parser

    @property
    def extensions(self) -> frozenset[str]:
        return frozenset(self._by_extension)

    @property
    def content_types(self) -> frozenset[ContentType]:
        return frozenset(parser.content_type for parser in self._parsers)

    def parser_for(self, path: Path) -> Parser:
        return self._by_extension.get(path.suffix.lower(), self._fallback)

    def is_binary(self, path: Path) -> bool:
        return path.suffix.lower() in BINARY_EXTENSIONS
