import sys
import types
from unittest.mock import MagicMock

from knowmcp.parsers.document import DocumentParser


def test_pdf_tables_extracted_as_separate_blocks(tmp_path, monkeypatch):
    # Mock pymupdf with a page holding a simple table in its words
    mock_doc = MagicMock()
    mock_page = MagicMock()
    mock_page.get_text.side_effect = lambda fmt="text": (
        "项目 Q1 Q2\nRevenue 1,000.00 1,200.00\nCost 500.00 600.00\nProfit 500.00 600.00"
        if fmt == "text" else [
            # words: 3-column table (label + 2 value columns)
            (10, 10, 30, 15, "Item"),    (50, 10, 70, 15, "Q1"),    (90, 10, 110, 15, "Q2"),
            (10, 20, 30, 25, "Revenue"), (50, 20, 70, 25, "100"),   (90, 20, 110, 25, "120"),
            (10, 30, 30, 35, "Cost"),    (50, 30, 70, 35, "50"),    (90, 30, 110, 35, "60"),
            (10, 40, 30, 45, "Profit"),  (50, 40, 70, 45, "50"),    (90, 40, 110, 45, "60"),
        ]
    )
    mock_doc.page_count = 1
    mock_doc.__iter__ = lambda _: iter([mock_page])
    mock_doc.__enter__ = lambda _: mock_doc
    mock_doc.__exit__ = lambda *_: None

    pymupdf_module = types.ModuleType("pymupdf")
    pymupdf_module.open = lambda _: mock_doc
    monkeypatch.setitem(sys.modules, "pymupdf", pymupdf_module)

    # Write a dummy PDF so Path.exists() passes
    pdf = tmp_path / "test.pdf"
    pdf.write_bytes(b"%PDF-1.4")

    parser = DocumentParser()
    blocks = parser.parse(pdf)

    # Expect 2 blocks: page text + extracted table
    assert len(blocks) == 2
    page_block, table_block = blocks

    assert page_block.metadata["kind"] == "page"
    assert "Revenue" in page_block.text

    assert table_block.metadata["kind"] == "table"
    assert table_block.metadata["table_source"] == "pdf"
    assert table_block.metadata["table_id"] == "page:1:table:0"
    assert table_block.metadata["table_columns"] == 3
    assert table_block.metadata["table_header_rows"] == 1
    assert table_block.metadata["table_rows"] == [0, 3]
    assert "|" in table_block.text
    assert "Revenue" in table_block.text
    assert "100" in table_block.text


def test_ocr_page_skips_word_tables(tmp_path, monkeypatch):
    # When a page is OCR'd, its word boxes no longer describe the text we index,
    # so no pdf_table block may be produced from them.
    table_text = "项目 Q1 Q2\nRevenue 1,000.00 1,200.00\nCost 500.00 600.00"
    mock_doc = MagicMock()
    mock_page = MagicMock()
    mock_page.get_text.side_effect = lambda fmt="text": table_text if fmt == "text" else [
        (10, 20, 30, 25, "Revenue"), (50, 20, 70, 25, "100"), (90, 20, 110, 25, "120"),
        (10, 30, 30, 35, "Cost"), (50, 30, 70, 35, "50"), (90, 30, 110, 35, "60"),
        (10, 40, 30, 45, "Profit"), (50, 40, 70, 45, "50"), (90, 40, 110, 45, "60"),
    ]
    mock_doc.page_count = 1
    mock_doc.__iter__ = lambda _: iter([mock_page])
    mock_doc.__enter__ = lambda _: mock_doc
    mock_doc.__exit__ = lambda *_: None
    pymupdf_module = types.ModuleType("pymupdf")
    pymupdf_module.open = lambda _: mock_doc
    monkeypatch.setitem(sys.modules, "pymupdf", pymupdf_module)

    pdf = tmp_path / "scan.pdf"
    pdf.write_bytes(b"%PDF-1.4")
    parser = DocumentParser(ocr=MagicMock())
    monkeypatch.setattr(parser, "_ocr_pdf_page", lambda _page: (table_text, []))

    blocks = parser.reparse_with_ocr(pdf)

    assert [b.metadata["kind"] for b in blocks] == ["page"]
    assert blocks[0].metadata.get("ocr") is True
