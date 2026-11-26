from __future__ import annotations

import io
from collections.abc import Callable
from difflib import SequenceMatcher
from pathlib import Path

from ..logging import get_logger
from ..models import ContentType
from ..ocr.base import OcrEngine, OcrLine
from ..ocr.layout import filter_lines, reconstruct_rows
from ..quality import assess_text
from ..table_quality import quality_from_grid, quality_from_pdf_signals
from .base import Parser, TextBlock, image_worth_ocr
from .table_context import (
    TableContext,
    annotate_durations,
    document_key,
    extract_table_context,
    looks_like_table,
)
from .table_contract import make_table_metadata, render_markdown_table

logger = get_logger(__name__)

PDF_EXTENSIONS = frozenset({".pdf"})
DOCX_EXTENSIONS = frozenset({".docx"})
PPTX_EXTENSIONS = frozenset({".pptx"})


_DOCX_HEADING_MAX_CHARS = 50
_DOCX_HEADING_MIN_PT = 14


def _docx_heading_level(paragraph, breadcrumb: list[tuple[int, str]]) -> int | None:
    """Outline level of a heading paragraph, or None for body text.

    "Heading N" styles give N.  Without a heading style, a short line whose
    text runs are all bold, or all >= 14 pt, is a heading one level below the
    innermost open heading (level 1 when none is open).
    """
    style = paragraph.style.name if paragraph.style is not None else ""
    if style and style.startswith("Heading"):
        try:
            return max(int(style[len("Heading"):].strip()), 1)
        except ValueError:
            pass
    if len(paragraph.text.strip()) > _DOCX_HEADING_MAX_CHARS:
        return None
    runs = [r for r in paragraph.runs if r.text.strip()]
    if not runs:
        return None
    all_bold = all(r.bold for r in runs)
    large = all(
        r.font.size is not None and r.font.size.pt >= _DOCX_HEADING_MIN_PT for r in runs
    )
    if all_bold or large:
        return breadcrumb[-1][0] + 1 if breadcrumb else 1
    return None


class DocumentParser(Parser):
    """PDF / Word (.docx) / PowerPoint (.pptx) parser.

    Backed by optional dependencies: `pymupdf`, `python-docx`, `python-pptx`.
    When an OCR engine is supplied:

    - text-less / low-text PDF pages are rasterised and OCR'd;
    - images embedded in docx/pptx/pdf (figures, screenshots) are OCR'd too.
    """

    content_type = ContentType.DOCUMENT
    extensions = PDF_EXTENSIONS | DOCX_EXTENSIONS | PPTX_EXTENSIONS

    def __init__(
        self,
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
        inherit_table_context: bool = True,
        pdf_dedup_tables: bool = False,
        pdf_table_lead_chars: int = 0,
    ) -> None:
        self._ocr = ocr
        self._ocr_min_chars = ocr_min_chars
        self._pdf_dpi = pdf_dpi
        self._embedded_images = embedded_images
        self._embedded_images_min_page_chars = embedded_images_min_page_chars
        self._min_image_pixels = min_image_pixels
        self._max_image_pixels = max_image_pixels
        self._max_image_aspect_ratio = max_image_aspect_ratio
        self._ocr_min_confidence = ocr_min_confidence
        self._ocr_layout_rows = ocr_layout_rows
        self._ocr_garbled_page = ocr_garbled_page
        self._inherit_table_context = inherit_table_context
        self._pdf_dedup_tables = pdf_dedup_tables
        self._pdf_table_lead_chars = pdf_table_lead_chars
        # Company+year -> statement-level unit/currency.  A single annual report
        # is often split into statement and notes PDFs; the notes table needs
        # the unit stated on the statement page.  Bounded to avoid growth.
        self._context_store: dict[str, TableContext] = {}

    def parse(self, path: Path) -> list[TextBlock]:
        return self._parse(path, force_ocr=False)

    def reparse_with_ocr(
        self, path: Path, *, progress: Callable[[int, int], None] | None = None
    ) -> list[TextBlock]:
        """Force full-page OCR (ignore the text layer).

        Used to rescue PDFs flagged low-quality — their text layer exists but is
        garbled (embedded fonts without a ToUnicode CMap), so ``get_text`` returns
        wrong code points that cannot be retrieved. ``progress(page, total_pages)``
        is called after each page so callers can surface a live progress bar.
        """
        return self._parse(path, force_ocr=True, progress=progress)

    def _parse(
        self,
        path: Path,
        *,
        force_ocr: bool,
        progress: Callable[[int, int], None] | None = None,
    ) -> list[TextBlock]:
        suffix = path.suffix.lower()
        if suffix in PDF_EXTENSIONS:
            return self._parse_pdf(path, force_ocr=force_ocr, progress=progress)
        if suffix in DOCX_EXTENSIONS:
            return self._parse_docx(path)
        if suffix in PPTX_EXTENSIONS:
            return self._parse_pptx(path)
        return []

    # ------------------------------------------------------------------ OCR helpers

    def _ocr_image_bytes(self, blob: bytes) -> str:
        if self._ocr is None or not blob or not self._pixel_ok(blob):
            return ""
        try:
            return "\n".join(self._ocr_rows(blob)).strip()
        except Exception as exc:  # noqa: BLE001
            logger.warning("OCR failed for embedded image: %s", exc)
            return ""

    def _ocr_lines(self, blob: bytes) -> list[OcrLine]:
        """Filtered OCR lines with their boxes, before row reconstruction."""
        lines = self._ocr.image_to_lines(blob) if self._ocr is not None else []
        kept, dropped = filter_lines(lines, min_confidence=self._ocr_min_confidence)
        if dropped:
            logger.debug("OCR dropped %d low-confidence/symbol-only line(s)", dropped)
        return kept

    def _ocr_rows(self, blob: bytes) -> list[str]:
        """Structured OCR -> visual rows, after dropping junk lines.

        Boxes rebuild visual rows (screenshot/scanned tables); an engine without
        geometry yields one line per item. Low-confidence and symbol-only lines
        are dropped so decorative images/rules cannot pollute chunks.
        """
        kept = self._ocr_lines(blob)
        if self._ocr_layout_rows:
            return reconstruct_rows(kept)
        return [line.text.strip() for line in kept if line.text.strip()]

    def _pixel_ok(self, blob: bytes) -> bool:
        try:
            from PIL import Image

            with Image.open(io.BytesIO(blob)) as image:
                width, height = image.size
        except Exception:  # noqa: BLE001
            return True
        return image_worth_ocr(
            width,
            height,
            min_pixels=self._min_image_pixels,
            max_pixels=self._max_image_pixels,
            max_aspect_ratio=self._max_image_aspect_ratio,
        )

    # ------------------------------------------------------------------ PDF

    def _parse_pdf(
        self,
        path: Path,
        *,
        force_ocr: bool = False,
        progress: Callable[[int, int], None] | None = None,
    ) -> list[TextBlock]:
        try:
            import pymupdf
        except ImportError as exc:  # pragma: no cover
            raise ImportError(
                "PDF support requires 'pymupdf'. Install with: pip install pymupdf"
            ) from exc

        blocks: list[TextBlock] = []
        seen_images: set[int] = set()
        carry_group = ""
        with pymupdf.open(path) as document:
            if progress is not None:
                progress(0, document.page_count)
            for page_index, page in enumerate(document, start=1):
                text = page.get_text().strip()
                raw_len = len(text)
                used_ocr = False
                garbled_layer = False
                ocr_lines: list[OcrLine] = []
                if (
                    self._ocr is not None
                    and not force_ocr
                    and self._ocr_garbled_page
                    and text
                ):
                    # A text layer can exist yet be fake/garbled (embedded fonts
                    # without a ToUnicode CMap). Judge per page instead of waiting
                    # for a whole-document low-quality retry.
                    garbled_layer = assess_text(text)["garbled"]
                if self._ocr is not None and (
                    force_ocr or garbled_layer or raw_len < self._ocr_min_chars
                ):
                    ocr_text, ocr_lines = self._ocr_pdf_page(page)
                    if ocr_text:
                        # Trust OCR over a garbled/empty text layer.
                        if force_ocr or garbled_layer:
                            text = ocr_text
                        else:
                            text = f"{text}\n{ocr_text}".strip() if text else ocr_text
                        used_ocr = True
                text = annotate_durations(text)
                # Extract structured tables from native PDF text layer (word coords)
                page_tables: list = []
                words: list = []
                # Page text with table regions removed (indexed); None = keep
                # the full text.  Tables are indexed as their own blocks.
                prose: str | None = None
                # Group title from the previous page's bottom applies here only.
                prev_group, carry_group = carry_group, ""
                if text and not used_ocr and not garbled_layer and looks_like_table(text):
                    try:
                        from .pdf_table_words import (
                            extract_tables,
                            raw_lines,
                            text_above_bbox,
                            text_outside,
                            trailing_group,
                        )
                        words = page.get_text("words")
                        page_tables = extract_tables(words, carry_group=prev_group)
                        carry_group = trailing_group(words)
                        all_boxes = [t.bbox for t in page_tables if t.bbox is not None]
                        if self._pdf_dedup_tables and all_boxes:
                            prose = annotate_durations(text_outside(words, all_boxes)).strip()
                        if self._pdf_table_lead_chars > 0:
                            for table in page_tables:
                                if table.bbox is not None:
                                    lead = text_above_bbox(
                                        words, table.bbox, self._pdf_table_lead_chars, all_boxes
                                    )
                                    table.lead = lead
                    except Exception as exc:  # noqa: BLE001
                        logger.debug(
                            "Words-based table extraction failed for page %d: %s",
                            page_index, exc
                        )
                if text:
                    # Units/currency/footnotes are detected on the full page text.
                    context = self._table_context_for_page(text)
                    context_dict = context.to_dict() if context is not None else None
                    page_text_indexed = prose if prose is not None else text
                    # A pure-table page has no prose left after subtraction: no
                    # page block; its table chunks still carry the page number.
                    if page_text_indexed:
                        metadata: dict = {
                            "kind": "page",
                            "page": page_index,
                            "start_line": page_index,
                            "end_line": page_index,
                        }
                        if used_ocr:
                            metadata["ocr"] = True
                        if garbled_layer:
                            metadata["text_layer_garbled"] = True
                        if prose is not None:
                            metadata["tables_subtracted"] = len(page_tables)
                        if context_dict is not None:
                            metadata["table_context"] = context_dict
                        blocks.append(TextBlock(text=page_text_indexed, metadata=metadata))
                    for table_index, table in enumerate(page_tables):
                        table_id = f"page:{page_index}:table:{table_index}"
                        table_meta: dict = {
                            "kind": "table",
                            "table_source": "pdf",
                            "table_id": table_id,
                            "page": page_index,
                            "start_line": page_index,
                            "end_line": page_index,
                            "table_index": table_index,
                            "table_header": table.header_markdown(),
                            "table_header_rows": table.header_rows,
                            "table_columns": table.n_cols,
                            "table_rows": [0, len(table.rows)],
                            "table_quality": quality_from_pdf_signals(
                                **table.quality_signals()
                            ),
                        }
                        # Independent verification view: the source words in
                        # reading order, plus where they sit on the page.
                        if table.bbox is not None:
                            table_meta["table_bbox"] = [
                                round(value, 1) for value in table.bbox
                            ]
                            table_meta["page_size"] = [
                                round(page.rect.width, 1),
                                round(page.rect.height, 1),
                            ]
                            raw = "\n".join(raw_lines(words, table.bbox))
                            if raw:
                                table_meta["table_raw"] = raw[:6000]
                        # Units/currency stated elsewhere on the page still apply.
                        if context_dict is not None:
                            table_meta["table_context"] = context_dict
                        if table.row_groups:
                            table_meta["row_groups"] = table.row_groups
                        if table.lead:
                            table_meta["table_lead"] = table.lead
                        blocks.append(TextBlock(text=table.to_markdown(), metadata=table_meta))
                    if used_ocr and ocr_lines:
                        self._append_scan_table(
                            blocks, page, page_index, ocr_lines, path
                        )
                # Embedded figures only when the page is not text-rich (its text
                # is already in the layer) and was not OCR'd as a whole (a scanned
                # page image would otherwise be OCR'd twice).
                if (
                    self._embedded_images
                    and not used_ocr
                    and not self._page_text_rich(raw_len)
                ):
                    blocks.extend(
                        self._pdf_embedded_images(document, page, page_index, seen_images)
                    )
                if progress is not None:
                    progress(page_index, document.page_count)
        return blocks

    def _page_text_rich(self, chars: int) -> bool:
        limit = self._embedded_images_min_page_chars
        return limit > 0 and chars >= limit

    def _lookup_context(self, key: str) -> TableContext | None:
        """Exact key first, then a same-year company name within OCR tolerance."""
        if key in self._context_store:
            return self._context_store[key]
        company, _, year = key.partition("|")
        for stored_key, context in self._context_store.items():
            stored_company, _, stored_year = stored_key.partition("|")
            if stored_year != year:
                continue
            if SequenceMatcher(None, company, stored_company).ratio() >= 0.85:
                return context
        return None

    def _table_context_for_page(self, text: str) -> TableContext | None:
        """Page context, with the report-level unit inherited from other pages.

        The statement page usually states "金额单位均为人民币元" once; the notes
        table pages then have no unit of their own.  The store is keyed by
        company + report year, so unrelated documents never share a unit.
        """
        key = document_key(text)
        context = extract_table_context(text)
        if context is not None and (context.unit or context.currency) and key:
            self._context_store[key] = TableContext(
                unit=context.unit, currency=context.currency
            )
            if len(self._context_store) > 256:
                self._context_store.pop(next(iter(self._context_store)))
        if self._inherit_table_context and key and looks_like_table(text):
            inherited = self._lookup_context(key)
            if inherited is not None:
                if context is None:
                    context = TableContext()
                context.unit = context.unit or inherited.unit
                context.currency = context.currency or inherited.currency
        if context is not None and (
            context.unit or context.currency or context.footnotes or context.column_units
        ):
            return context
        return None

    def _pdf_embedded_images(
        self, document, page, page_index: int, seen: set[int]
    ) -> list[TextBlock]:
        if self._ocr is None:
            return []
        found: list[TextBlock] = []
        try:
            images = page.get_images(full=True)
        except Exception:  # noqa: BLE001
            return []
        for entry in images:
            xref = entry[0]
            if xref in seen:
                continue
            seen.add(xref)
            try:
                blob = document.extract_image(xref).get("image")
            except Exception:  # noqa: BLE001
                continue
            text = self._ocr_image_bytes(blob or b"")
            if text:
                found.append(
                    TextBlock(
                        text=text,
                        metadata={
                            "kind": "image",
                            "page": page_index,
                            "start_line": page_index,
                            "end_line": page_index,
                            "ocr": True,
                        },
                    )
                )
        return found

    def _ocr_pdf_page(self, page) -> tuple[str, list[OcrLine]]:
        """OCR one rendered page; returns visual text plus lines with boxes."""
        if self._ocr is None:
            return "", []
        try:
            pixmap = page.get_pixmap(dpi=self._pdf_dpi)
            lines = self._ocr_lines(pixmap.tobytes("png"))
            if self._ocr_layout_rows:
                text = "\n".join(reconstruct_rows(lines)).strip()
            else:
                text = "\n".join(
                    line.text.strip() for line in lines if line.text.strip()
                ).strip()
            return text, lines
        except Exception as exc:  # noqa: BLE001
            logger.warning("OCR failed for page %s: %s", getattr(page, "number", "?"), exc)
            return "", []

    def _append_scan_table(self, blocks, page, page_index, lines, path) -> None:
        """Add a table block for a scanned page, from OCR line geometry."""
        from ..ocr.grid import parse_grid
        from .scan_table import header_row_count, render_grid_markdown, trim_scan_lines

        trimmed = trim_scan_lines(lines)
        if trimmed is None:
            return
        try:
            # _scale_lines divides by ``scale``: pixels / (dpi/72) = points.
            scale = self._pdf_dpi / 72
            heights = sorted(line.height for line in trimmed if line.height > 0)
            row_tolerance = (
                max(2.0, heights[len(heights) // 2] * 0.5 / scale)
                if heights else None
            )
            grid = parse_grid(
                trimmed,
                scale=scale,
                merge=False,
                row_tolerance=row_tolerance,
            )
        except Exception as exc:  # noqa: BLE001
            logger.debug("Scan table grid failed for page %s: %s", page_index, exc)
            return
        if grid is None or grid.n_rows < 3 or grid.n_cols < 2:
            return
        rendered = render_grid_markdown(grid)
        if rendered is None:
            return
        text, header = rendered
        table_id = f"page:{page_index}:scan_table:0"
        header_rows = header_row_count(grid)
        table_meta = make_table_metadata(
            table_source="pdf_scan",
            table_id=table_id,
            table_index=0,
            table_header=header,
            table_columns=grid.n_cols,
            table_rows=[0, grid.n_rows - header_rows],
            page=page_index,
            start_line=page_index,
            end_line=page_index,
            table_quality=quality_from_grid(grid.to_dict(table_id, path.name)),
        )
        if grid.bbox is not None:
            table_meta["table_bbox"] = [round(value, 1) for value in grid.bbox]
        table_meta["page_size"] = [
            round(page.rect.width, 1),
            round(page.rect.height, 1),
        ]
        raw = "\n".join(reconstruct_rows(trimmed)).strip()
        if raw:
            table_meta["table_raw"] = raw[:6000]
        blocks.append(TextBlock(text=text, metadata=table_meta))

    # ------------------------------------------------------------------ DOCX

    def _parse_docx(self, path: Path) -> list[TextBlock]:
        try:
            import docx
        except ImportError as exc:  # pragma: no cover
            raise ImportError(
                "Word support requires 'python-docx'. Install with: pip install python-docx"
            ) from exc

        from docx.table import Table
        from docx.text.paragraph import Paragraph

        document = docx.Document(str(path))
        blocks: list[TextBlock] = []
        buffer: list[str] = []
        # Open headings, outermost first: [(level, title), ...]
        breadcrumb: list[tuple[int, str]] = []

        def add_block(
            text: str, metadata: dict, *, prefix_section: bool = True
        ) -> None:
            # The section path is stored and prefixed to ordinary text, so a
            # chunk keeps its chapter context. Table blocks keep it in
            # table_lead instead: the Markdown table header must stay first.
            if breadcrumb:
                path_text = " > ".join(t for _, t in breadcrumb)
                metadata["heading"] = breadcrumb[-1][1]
                metadata["section_path"] = path_text
                if prefix_section:
                    text = f"{path_text}\n{text}"
            blocks.append(TextBlock(text=text, metadata=metadata))

        def flush() -> None:
            nonlocal buffer
            text = "\n".join(buffer).strip()
            if text:
                add_block(text, {"kind": "paragraph"})
            buffer = []

        # Paragraphs and tables in document order (w:p / w:tbl under body).
        table_index = 0
        for child in document.element.body.iterchildren():
            tag = child.tag.rsplit("}", 1)[-1]
            if tag == "tbl":
                flush()
                table = Table(child, document)
                table_rows = list(table.rows)
                if not table_rows:
                    continue
                header = [cell.text.strip() for cell in table_rows[0].cells]
                data_rows = [
                    [cell.text.strip() for cell in row.cells]
                    for row in table_rows[1:]
                ]
                columns = len(header)
                for row in data_rows:
                    columns = max(columns, len(row))
                text, table_header = render_markdown_table(header, data_rows)
                if not text:
                    continue
                table_id = f"docx:table:{table_index}"
                table_meta = make_table_metadata(
                    table_source="docx",
                    table_id=table_id,
                    table_index=table_index,
                    table_header=table_header,
                    table_columns=columns,
                    table_rows=[0, len(data_rows)],
                    table=table_index + 1,
                )
                if breadcrumb:
                    table_meta["table_lead"] = " > ".join(t for _, t in breadcrumb)
                add_block(text, table_meta, prefix_section=False)
                table_index += 1
                continue
            if tag != "p":
                continue
            paragraph = Paragraph(child, document)
            content = paragraph.text.strip()
            if not content:
                continue
            level = _docx_heading_level(paragraph, breadcrumb)
            if level is None:
                buffer.append(content)
                continue
            flush()
            breadcrumb = [(lv, t) for lv, t in breadcrumb if lv < level]
            breadcrumb.append((level, content))
        flush()

        if self._embedded_images:
            for image_index, blob in enumerate(self._docx_images(document), start=1):
                text = self._ocr_image_bytes(blob)
                if text:
                    blocks.append(
                        TextBlock(
                            text=text,
                            metadata={"kind": "image", "image": image_index, "ocr": True},
                        )
                    )
        return blocks

    @staticmethod
    def _docx_images(document):
        for rel in document.part.rels.values():
            try:
                if getattr(rel, "is_external", False):
                    continue
                if rel.reltype.rsplit("/", 1)[-1] != "image":
                    continue
                yield rel.target_part.blob
            except Exception:  # noqa: BLE001
                continue

    # ------------------------------------------------------------------ PPTX

    def _parse_pptx(self, path: Path) -> list[TextBlock]:
        try:
            from pptx import Presentation
            from pptx.enum.shapes import MSO_SHAPE_TYPE
        except ImportError as exc:  # pragma: no cover
            raise ImportError(
                "PowerPoint support requires 'python-pptx'. "
                "Install with: pip install python-pptx"
            ) from exc

        presentation = Presentation(str(path))

        def iter_shapes(shapes):
            # Slides built with "native" templates often nest everything inside
            # group shapes; iterating only top-level shapes would extract nothing.
            for shape in shapes:
                yield shape
                if getattr(shape, "shape_type", None) == MSO_SHAPE_TYPE.GROUP:
                    yield from iter_shapes(shape.shapes)

        blocks: list[TextBlock] = []
        for slide_index, slide in enumerate(presentation.slides, start=1):
            parts: list[str] = []
            image_parts: list[str] = []
            for shape in iter_shapes(slide.shapes):
                if getattr(shape, "has_text_frame", False) and shape.has_text_frame:
                    text = shape.text_frame.text.strip()
                    if text:
                        parts.append(text)
                if getattr(shape, "has_table", False) and shape.has_table:
                    for row in shape.table.rows:
                        line = " | ".join(cell.text.strip() for cell in row.cells)
                        if line.strip(" |"):
                            parts.append(line)
                if self._embedded_images and shape.shape_type == MSO_SHAPE_TYPE.PICTURE:
                    try:
                        text = self._ocr_image_bytes(shape.image.blob)
                    except Exception:  # noqa: BLE001
                        text = ""
                    if text:
                        image_parts.append(text)
            notes = self._pptx_notes(slide)
            if notes:
                parts.append(notes)
            text = "\n".join(parts + image_parts).strip()
            if text:
                metadata: dict = {
                    "kind": "slide",
                    "slide": slide_index,
                    "start_line": slide_index,
                    "end_line": slide_index,
                }
                if image_parts:
                    metadata["ocr"] = True
                blocks.append(TextBlock(text=text, metadata=metadata))
        return blocks

    @staticmethod
    def _pptx_notes(slide) -> str:
        try:
            if slide.has_notes_slide:
                frame = slide.notes_slide.notes_text_frame
                return frame.text.strip() if frame is not None else ""
        except Exception:  # noqa: BLE001
            return ""
        return ""
