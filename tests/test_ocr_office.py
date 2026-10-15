from __future__ import annotations

import io

import pytest

from knowmcp.config import OcrSettings
from knowmcp.models import ContentType
from knowmcp.ocr import build_ocr
from knowmcp.ocr.base import OcrEngine
from knowmcp.ocr.cache import CachingOcrEngine
from knowmcp.parsers.document import DocumentParser
from knowmcp.parsers.image import ImageParser


class _FakeOcr(OcrEngine):
    name = "fake"

    def image_to_text(self, image: bytes) -> str:
        return "OCR-OUTPUT-TEXT"


class _CountingOcr(OcrEngine):
    name = "counting"

    def __init__(self) -> None:
        self.calls = 0

    def image_to_text(self, image: bytes) -> str:
        self.calls += 1
        return "TEXT"


def _png_bytes(size: tuple[int, int] = (200, 200)) -> bytes:
    image = pytest.importorskip("PIL.Image").new("RGB", size, "white")
    buffer = io.BytesIO()
    image.save(buffer, format="PNG")
    return buffer.getvalue()


def test_image_worth_ocr_geometry_gate() -> None:
    from knowmcp.parsers.base import image_worth_ocr

    assert image_worth_ocr(200, 200)
    assert not image_worth_ocr(1000, 50)  # wide sliver (ratio 20)
    assert not image_worth_ocr(50, 1000)  # tall sliver
    assert not image_worth_ocr(100, 100)  # too small (< 40k px)
    assert image_worth_ocr(100, 100, min_pixels=0)
    assert image_worth_ocr(4001, 4000) is False  # too large (> 16M px)
    assert image_worth_ocr(1000, 50, max_aspect_ratio=0)  # ratio check off
    assert not image_worth_ocr(0, 200)


def test_image_parser_skips_sliver(tmp_path) -> None:
    path = tmp_path / "banner.png"
    path.write_bytes(_png_bytes((1000, 40)))
    ocr = _CountingOcr()
    assert ImageParser(ocr=ocr).parse(path) == []
    assert ocr.calls == 0


def test_pptx_sliver_image_is_not_ocred(tmp_path) -> None:
    pptx = pytest.importorskip("pptx")
    image_path = tmp_path / "banner.png"
    image_path.write_bytes(_png_bytes((1000, 40)))

    presentation = pptx.Presentation()
    slide = presentation.slides.add_slide(presentation.slide_layouts[6])
    slide.shapes.add_picture(str(image_path), 0, 0, width=1000000)
    presentation.save(str(tmp_path / "banner.pptx"))

    ocr = _CountingOcr()
    blocks = DocumentParser(ocr=ocr).parse(tmp_path / "banner.pptx")
    assert ocr.calls == 0
    assert not any(block.metadata.get("kind") == "image" for block in blocks)


def test_build_ocr_disabled_returns_none() -> None:
    assert build_ocr(OcrSettings(enabled=False)) is None
    assert build_ocr(OcrSettings(provider="none")) is None


def test_image_parser_without_ocr_is_skipped(tmp_path) -> None:
    path = tmp_path / "shot.png"
    path.write_bytes(b"not-a-real-image")
    assert ImageParser(ocr=None).parse(path) == []


def test_image_parser_uses_ocr(tmp_path) -> None:
    path = tmp_path / "shot.png"
    path.write_bytes(b"not-a-real-image")
    blocks = ImageParser(ocr=_FakeOcr()).parse(path)
    assert len(blocks) == 1
    assert blocks[0].metadata["kind"] == "image"
    assert "OCR-OUTPUT-TEXT" in blocks[0].text


def test_pptx_parser(tmp_path) -> None:
    pptx = pytest.importorskip("pptx")
    presentation = pptx.Presentation()
    slide = presentation.slides.add_slide(presentation.slide_layouts[5])
    slide.shapes.title.text = "Roadmap"
    box = slide.shapes.add_textbox(0, 0, 100, 100)
    box.text_frame.text = "Ship Phase 1"
    presentation.save(str(tmp_path / "deck.pptx"))

    blocks = DocumentParser().parse(tmp_path / "deck.pptx")
    text = "\n".join(block.text for block in blocks)
    assert "Roadmap" in text
    assert "Ship Phase 1" in text
    assert blocks[0].metadata["kind"] == "slide"
    assert blocks[0].metadata["slide"] == 1


def test_pptx_parser_reads_text_inside_group_shapes(tmp_path) -> None:
    pptx = pytest.importorskip("pptx")
    presentation = pptx.Presentation()
    slide = presentation.slides.add_slide(presentation.slide_layouts[5])
    group = slide.shapes.add_group_shape()
    box = group.shapes.add_textbox(0, 0, 100, 100)
    box.text_frame.text = "Grouped insight"
    presentation.save(str(tmp_path / "grouped.pptx"))

    blocks = DocumentParser().parse(tmp_path / "grouped.pptx")
    text = "\n".join(block.text for block in blocks)
    assert "Grouped insight" in text


def test_pdf_ocr_fallback_on_blank_page(tmp_path) -> None:
    pymupdf = pytest.importorskip("pymupdf")
    path = tmp_path / "scan.pdf"
    document = pymupdf.open()
    first = document.new_page()
    first.insert_text((72, 72), "Real text on page one")
    document.new_page()  # blank page -> should be OCR'd
    document.save(str(path))
    document.close()

    blocks = DocumentParser(ocr=_FakeOcr(), ocr_min_chars=5).parse(path)
    assert len(blocks) == 2
    assert "Real text on page one" in blocks[0].text
    assert blocks[0].metadata.get("ocr") is None
    assert blocks[1].metadata.get("ocr") is True
    assert "OCR-OUTPUT-TEXT" in blocks[1].text


def test_image_content_type() -> None:
    assert ImageParser().content_type is ContentType.IMAGE


def test_ocr_cache_dedupes_and_persists(tmp_path) -> None:
    inner = _CountingOcr()
    engine = CachingOcrEngine(inner, db_path=tmp_path / "cache.db", maxsize=8)
    assert engine.image_to_text(b"same") == "TEXT"
    assert engine.image_to_text(b"same") == "TEXT"
    assert inner.calls == 1
    assert engine.image_to_text(b"other") == "TEXT"
    assert inner.calls == 2
    engine.close()

    fresh = _CountingOcr()
    reopened = CachingOcrEngine(fresh, db_path=tmp_path / "cache.db", maxsize=8)
    assert reopened.image_to_text(b"same") == "TEXT"
    assert fresh.calls == 0
    reopened.close()


def test_pptx_embedded_image_is_ocred(tmp_path) -> None:
    pptx = pytest.importorskip("pptx")
    image_path = tmp_path / "pic.png"
    image_path.write_bytes(_png_bytes())

    presentation = pptx.Presentation()
    slide = presentation.slides.add_slide(presentation.slide_layouts[6])
    box = slide.shapes.add_textbox(0, 0, 100, 50)
    box.text_frame.text = "Slide body"
    slide.shapes.add_picture(str(image_path), 0, 100, width=1000000)
    presentation.save(str(tmp_path / "withimg.pptx"))

    blocks = DocumentParser(ocr=_FakeOcr(), min_image_pixels=1).parse(
        tmp_path / "withimg.pptx"
    )
    text = "\n".join(block.text for block in blocks)
    assert "Slide body" in text
    assert "OCR-OUTPUT-TEXT" in text


def test_docx_embedded_image_is_ocred(tmp_path) -> None:
    docx = pytest.importorskip("docx")
    image_path = tmp_path / "pic.png"
    image_path.write_bytes(_png_bytes())

    document = docx.Document()
    document.add_paragraph("Word body")
    document.add_picture(str(image_path))
    document.save(str(tmp_path / "withimg.docx"))

    blocks = DocumentParser(ocr=_FakeOcr(), min_image_pixels=1).parse(
        tmp_path / "withimg.docx"
    )
    assert any(block.metadata.get("kind") == "image" for block in blocks)
    assert any("OCR-OUTPUT-TEXT" in block.text for block in blocks)


def test_pdf_embedded_image_is_ocred(tmp_path) -> None:
    pymupdf = pytest.importorskip("pymupdf")
    path = tmp_path / "doc_with_image.pdf"
    document = pymupdf.open()
    page = document.new_page()
    page.insert_text((72, 72), "This page has plenty of real text content.")
    page.insert_image(pymupdf.Rect(72, 120, 272, 320), stream=_png_bytes())
    document.save(str(path))
    document.close()

    blocks = DocumentParser(ocr=_FakeOcr(), ocr_min_chars=5, min_image_pixels=1).parse(path)
    assert any(block.metadata.get("kind") == "image" for block in blocks)
    assert any("OCR-OUTPUT-TEXT" in block.text for block in blocks)


def test_pdf_embedded_image_skipped_when_page_text_rich(tmp_path) -> None:
    pymupdf = pytest.importorskip("pymupdf")
    path = tmp_path / "text_layer.pdf"
    document = pymupdf.open()
    page = document.new_page()
    # Text-based page (like a PPT exported to PDF): plenty of text in the layer.
    page.insert_text((72, 72), "Real slide text layer content. " * 6)
    page.insert_image(pymupdf.Rect(72, 300, 272, 500), stream=_png_bytes())
    document.save(str(path))
    document.close()

    parser = DocumentParser(
        ocr=_FakeOcr(),
        ocr_min_chars=5,
        min_image_pixels=1,
        embedded_images_min_page_chars=100,
    )
    blocks = parser.parse(path)
    assert not any(block.metadata.get("kind") == "image" for block in blocks)


def test_pdf_embedded_image_ocr_when_threshold_disabled(tmp_path) -> None:
    pymupdf = pytest.importorskip("pymupdf")
    path = tmp_path / "text_layer0.pdf"
    document = pymupdf.open()
    page = document.new_page()
    page.insert_text((72, 72), "Real slide text layer content. " * 6)
    page.insert_image(pymupdf.Rect(72, 300, 272, 500), stream=_png_bytes())
    document.save(str(path))
    document.close()

    parser = DocumentParser(
        ocr=_FakeOcr(),
        ocr_min_chars=5,
        min_image_pixels=1,
        embedded_images_min_page_chars=0,  # 0 = always OCR embedded images
    )
    blocks = parser.parse(path)
    assert any(block.metadata.get("kind") == "image" for block in blocks)


def test_pdf_reparse_with_ocr_forces_ocr_on_text_page(tmp_path) -> None:
    pymupdf = pytest.importorskip("pymupdf")
    path = tmp_path / "text.pdf"
    document = pymupdf.open()
    page = document.new_page()
    page.insert_text((72, 72), "This page has plenty of real text content.")
    document.save(str(path))
    document.close()

    parser = DocumentParser(ocr=_FakeOcr(), ocr_min_chars=5)
    # Normal parse: text-rich page -> no OCR.
    assert all(b.metadata.get("ocr") is None for b in parser.parse(path))
    # Forced re-parse: OCR runs even though the text layer is present.
    seen: list[tuple[int, int]] = []
    forced = parser.reparse_with_ocr(path, progress=lambda page, total: seen.append((page, total)))
    assert any(b.metadata.get("ocr") is True for b in forced)
    assert any("OCR-OUTPUT-TEXT" in b.text for b in forced)
    # Progress is reported for the whole document, including a 0-page start.
    assert seen == [(0, 1), (1, 1)]
