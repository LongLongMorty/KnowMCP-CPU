from __future__ import annotations

from knowmcp.ocr.base import OcrLine
from knowmcp.ocr.grid import GridCell, TableGrid
from knowmcp.parsers.scan_table import (
    dense_rows,
    render_grid_markdown,
    trim_scan_lines,
)


def _grid(rows, cols, cells, header_rows=1) -> TableGrid:
    return TableGrid(
        n_rows=rows,
        n_cols=cols,
        header_rows=header_rows,
        cells=cells,
    )


def test_dense_rows_fills_rowspan_and_colspan() -> None:
    grid = _grid(
        3,
        3,
        [
            GridCell(0, 0, "项目"),
            GridCell(0, 1, "金额"),
            GridCell(0, 2, "备注"),
            GridCell(1, 0, "合并", rowspan=2),
            GridCell(1, 1, "100"),
            GridCell(2, 1, "60"),
        ],
    )
    matrix = dense_rows(grid)
    assert [row[0] for row in matrix[1:]] == ["合并", "合并"]
    assert matrix[2][1] == "60"


def test_render_grid_markdown_rectangular() -> None:
    grid = _grid(
        3,
        3,
        [
            GridCell(0, 0, "项目"),
            GridCell(0, 1, "金额"),
            GridCell(0, 2, "备注"),
            GridCell(1, 0, "收入"),
            GridCell(1, 1, "100"),
            GridCell(2, 0, "成本"),
            GridCell(2, 1, "60"),
        ],
    )
    rendered = render_grid_markdown(grid)
    assert rendered is not None
    text, header = rendered
    assert header == "| 项目 | 金额 | 备注 |\n|---|---|---|"
    lines = text.splitlines()
    assert len(lines) == 4  # header + separator + 2 body rows
    assert lines[2] == "| 收入 | 100 |  |"
    assert lines[3] == "| 成本 | 60 |  |"


def test_render_grid_markdown_flattens_multilevel_header() -> None:
    grid = _grid(
        4,
        2,
        [
            GridCell(0, 0, "项目"),
            GridCell(0, 1, "2024"),
            GridCell(1, 1, "Q1"),
            GridCell(2, 0, "收入"),
            GridCell(2, 1, "100"),
            GridCell(3, 0, "成本"),
            GridCell(3, 1, "60"),
        ],
        header_rows=2,
    )
    rendered = render_grid_markdown(grid)
    assert rendered is not None
    text, _ = rendered
    assert text.splitlines()[0] == "| 项目 | 2024 Q1 |"


def test_render_grid_markdown_rejects_degenerate_grid() -> None:
    assert render_grid_markdown(_grid(3, 1, [GridCell(0, 0, "x")])) is None
    assert render_grid_markdown(_grid(1, 3, [GridCell(0, 0, "x")])) is None


def test_trim_scan_lines_drops_title_and_signature() -> None:
    lines = [
        OcrLine("合并资产负债表", (10, 5, 200, 15)),
        OcrLine("项目", (10, 30, 60, 40)),
        OcrLine("金额", (100, 30, 150, 40)),
        OcrLine("备注", (190, 30, 240, 40)),
        OcrLine("流动资产：", (10, 60, 100, 70)),
        OcrLine("收入", (10, 90, 60, 100)),
        OcrLine("100", (100, 90, 150, 100)),
        OcrLine("200", (190, 90, 240, 100)),
        OcrLine("成本", (10, 120, 60, 130)),
        OcrLine("60", (100, 120, 150, 130)),
        OcrLine("80", (190, 120, 240, 130)),
        OcrLine("法定代表人", (10, 150, 100, 160)),
    ]
    trimmed = trim_scan_lines(lines)
    assert trimmed is not None
    texts = [line.text for line in trimmed]
    assert "合并资产负债表" not in texts
    assert "法定代表人" not in texts
    assert "项目" in texts  # column header, above the section label
    assert "流动资产：" not in texts  # one-cell section label is dropped
    assert "收入" in texts and "成本" in texts


def test_document_parser_builds_scan_table_block(tmp_path, monkeypatch) -> None:
    import pymupdf

    from knowmcp.parsers.document import DocumentParser

    path = tmp_path / "scan.pdf"
    document = pymupdf.open()
    document.new_page(width=300, height=200)
    document.save(str(path))
    document.close()

    lines = [
        OcrLine("合并资产负债表", (10, 5, 200, 15)),
        OcrLine("项目", (10, 30, 60, 40)),
        OcrLine("金额", (100, 30, 150, 40)),
        OcrLine("备注", (190, 30, 240, 40)),
        OcrLine("收入", (10, 60, 60, 70)),
        OcrLine("100", (100, 60, 150, 70)),
        OcrLine("200", (190, 60, 240, 70)),
        OcrLine("成本", (10, 90, 60, 100)),
        OcrLine("60", (100, 90, 150, 100)),
        OcrLine("80", (190, 90, 240, 100)),
        OcrLine("法定代表人", (10, 120, 100, 130)),
    ]
    parser = DocumentParser(ocr=object())
    monkeypatch.setattr(parser, "_ocr_pdf_page", lambda _page: ("table text", lines))

    blocks = parser.reparse_with_ocr(path)

    tables = [block for block in blocks if block.metadata.get("kind") == "table"]
    assert tables, "scan page should produce a table block"
    meta = tables[0].metadata
    assert meta["table_source"] == "pdf_scan"
    assert meta["table_quality"]["status"] == "review"
    assert meta["table_bbox"]
    assert meta["page_size"] == [300.0, 200.0]
    assert "收入" in meta["table_raw"]
    assert "| 收入 | 100 | 200 |" in tables[0].text
    assert "合并资产负债表" not in tables[0].text
    assert "法定代表人" not in tables[0].text
