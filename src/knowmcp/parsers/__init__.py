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
        ".iso", ".img", ".dmg", ".msi", ".apk", ".vmdk", ".vhd", ".vhdx",
        ".psd", ".ai", ".dwg", ".dxf", ".pst", ".ost", ".mdb", ".accdb",
        ".pdb", ".pkl", ".npy", ".npz", ".pt", ".pth", ".onnx", ".safetensors",
        ".mpg", ".mpeg", ".wmv", ".flv", ".webm", ".m4a", ".aac", ".ogg", ".wma",
    }
)


def looks_binary(path: Path, probe_size: int = 8192) -> bool:
    """Heuristic for files with an unknown extension: NUL bytes in the first
    block mean it is not text (UTF-16 text is accepted via its BOM)."""
    try:
        with path.open("rb") as handle:
            probe = handle.read(probe_size)
    except OSError:
        return False
    if probe.startswith((b"\xff\xfe", b"\xfe\xff")):
        return False
    return b"\x00" in probe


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
        ocr_min_confidence: float = 0.5,
        ocr_layout_rows: bool = True,
        ocr_garbled_page: bool = True,
        spreadsheet_rows_per_block: int = 40,
        spreadsheet_max_blocks: int = 0,
        office_enabled: bool = True,
        office_soffice: str = "",
        office_timeout: float = 120.0,
        html_to_markdown: bool = True,
        inherit_table_context: bool = True,
        pdf_dedup_tables: bool = False,
        pdf_table_lead_chars: int = 0,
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
            ocr_min_confidence=ocr_min_confidence,
            ocr_layout_rows=ocr_layout_rows,
            ocr_garbled_page=ocr_garbled_page,
            inherit_table_context=inherit_table_context,
            pdf_dedup_tables=pdf_dedup_tables,
            pdf_table_lead_chars=pdf_table_lead_chars,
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
                min_confidence=ocr_min_confidence,
                layout_rows=ocr_layout_rows,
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

    def is_supported(self, path: Path) -> bool:
        """True when a dedicated parser handles this extension."""
        return path.suffix.lower() in self._by_extension

    def unsupported_reason(self, path: Path) -> str | None:
        """Why *path* cannot be indexed, or None when it can be tried.

        Known binary extensions are rejected by name. Extensions with no parser
        fall back to plain text, so they are sniffed: a NUL byte means binary.
        """
        suffix = path.suffix.lower()
        if suffix in BINARY_EXTENSIONS:
            return f"不支持的文件类型 {suffix}"
        if suffix not in self._by_extension and looks_binary(path):
            return f"无法识别的二进制文件{(' ' + suffix) if suffix else ''}"
        return None
