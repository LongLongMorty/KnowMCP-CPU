from __future__ import annotations

import pytest

from knowmcp.ocr.base import OcrLine
from knowmcp.ocr.cache import CachingOcrEngine
from knowmcp.ocr.layout import filter_lines, reconstruct_rows
from knowmcp.parsers.document import DocumentParser


def test_reconstruct_rows_from_boxes() -> None:
    lines = [
        OcrLine("值2", (120, 40, 160, 52), 0.9),
        OcrLine("指标B", (10, 41, 60, 53), 0.9),
        OcrLine("值1", (120, 10, 160, 22), 0.9),
        OcrLine("指标A", (10, 10, 60, 22), 0.9),
    ]
    assert reconstruct_rows(lines) == ["指标A  值1", "指标B  值2"]


def test_reconstruct_rows_without_geometry_keeps_lines() -> None:
    assert reconstruct_rows([OcrLine("a"), OcrLine("b")]) == ["a", "b"]


def test_filter_lines_drops_low_confidence_and_symbols() -> None:
    lines = [
        OcrLine("收入 100", score=0.9),
        OcrLine("—— |", score=0.9),
        OcrLine("乱码", score=0.2),
    ]
    kept, dropped = filter_lines(lines, min_confidence=0.5)
    assert [line.text for line in kept] == ["收入 100"]
    assert dropped == 2


def test_filter_lines_keeps_currency_symbol() -> None:
    kept, dropped = filter_lines([OcrLine("$", score=0.9)])
    assert [line.text for line in kept] == ["$"]
    assert dropped == 0


def test_filter_lines_strips_sort_arrows_and_checkboxes() -> None:
    lines = [
        OcrLine("⇩Resistance", score=0.9),
        OcrLine("☑", score=0.9),
        OcrLine("正常文本", score=0.9),
    ]
    kept, dropped = filter_lines(lines)
    assert [line.text for line in kept] == ["Resistance", "正常文本"]
    assert dropped == 1


class _InnerOcr:
    name = "fake"

    def __init__(self) -> None:
        self.calls = 0

    def image_to_text(self, image: bytes) -> str:  # pragma: no cover - fallback
        return "\n".join(line.text for line in self.image_to_lines(image))

    def image_to_lines(self, image: bytes) -> list[OcrLine]:
        self.calls += 1
        return [OcrLine("a", (0, 0, 10, 10), 0.9), OcrLine("b", (20, 0, 30, 10), 0.9)]


def test_ocr_cache_roundtrips_structured_lines(tmp_path) -> None:
    inner = _InnerOcr()
    cache = CachingOcrEngine(inner, db_path=tmp_path / "ocr.db", maxsize=8)
    try:
        first = cache.image_to_lines(b"image-bytes")
        second = cache.image_to_lines(b"image-bytes")
    finally:
        cache.close()
    assert inner.calls == 1  # second call served from the cache
    assert [line.text for line in second] == [line.text for line in first]
    assert [line.box for line in second] == [line.box for line in first]


class _BoxOcr:
    name = "box-ocr"

    def image_to_text(self, image: bytes) -> str:  # pragma: no cover
        return "OCRROW"

    def image_to_lines(self, image: bytes) -> list[OcrLine]:
        return [OcrLine("OCRROW", (72, 72, 200, 84), 0.9)]


def test_garbled_text_layer_page_is_ocrd(tmp_path, monkeypatch) -> None:
    pymupdf = pytest.importorskip("pymupdf")
    path = tmp_path / "fake-layer.pdf"
    document = pymupdf.open()
    page = document.new_page()
    page.insert_text((72, 72), "this text layer exists but is wrong " * 3)
    document.save(str(path))
    document.close()

    monkeypatch.setattr(
        "knowmcp.parsers.document.assess_text", lambda text: {"garbled": True}
    )
    blocks = DocumentParser(ocr=_BoxOcr(), ocr_min_chars=1).parse(path)

    assert "OCRROW" in blocks[0].text
    assert blocks[0].metadata.get("text_layer_garbled") is True
    assert blocks[0].metadata.get("ocr") is True
