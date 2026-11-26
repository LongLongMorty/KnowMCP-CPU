from __future__ import annotations

from pathlib import Path

import pytest
from PIL import Image

import knowmcp.ocr.grid as grid_module
from knowmcp.ocr.base import OcrLine
from knowmcp.ocr.grid import (
    GridCell,
    TableGrid,
    _anchor_grid,
    _drop_unit_row,
    _header_rows,
    _index_of,
    _merge_section_rows,
    _shaded_grid,
    parse_grid,
)
from knowmcp.parsers.document import DocumentParser
from knowmcp.parsers.image import ImageParser


class _FakeOcr:
    name = "fake"

    def image_to_lines(self, data: bytes) -> list[OcrLine]:
        return [
            OcrLine("A", (10, 10, 40, 25), 1.0),
            OcrLine("B", (150, 10, 180, 25), 1.0),
            OcrLine("1", (10, 60, 40, 75), 1.0),
            OcrLine("2", (150, 60, 180, 75), 1.0),
        ]

    def image_to_text(self, data: bytes) -> str:
        return "\n".join(line.text for line in self.image_to_lines(data))


class _TableLikeOcr(_FakeOcr):
    """Table-looking text, used when grid recovery itself is unavailable."""

    def image_to_lines(self, data: bytes) -> list[OcrLine]:
        return [
            OcrLine("Total Amount", (10, 10, 120, 25), 1.0),
            OcrLine("1,000.00", (10, 60, 80, 75), 1.0),
            OcrLine("2,000.00", (150, 60, 220, 75), 1.0),
        ]


class _ProseOcr(_FakeOcr):
    def image_to_lines(self, data: bytes) -> list[OcrLine]:
        return [OcrLine("hello world", (10, 10, 120, 25), 1.0)]


def test_parse_grid_row_tolerance_keeps_tight_rows() -> None:
    # Row pitch 26px, line height 24px: the default 1.2x tolerance merges them.
    lines = [
        OcrLine("A", (10, 10, 40, 34)),
        OcrLine("B", (100, 10, 130, 34)),
        OcrLine("1", (10, 36, 40, 60)),
        OcrLine("2", (100, 36, 130, 60)),
    ]
    default = parse_grid(lines)
    tight = parse_grid(lines, row_tolerance=8)
    assert default is not None and tight is not None
    assert tight.n_rows > default.n_rows


def test_document_parser_keeps_ocr_line_boxes() -> None:
    parser = DocumentParser(ocr=_FakeOcr())
    lines = parser._ocr_lines(b"image")
    assert [line.text for line in lines] == ["A", "B", "1", "2"]
    assert lines[0].box == (10, 10, 40, 25)


def test_ocr_pdf_page_returns_lines(tmp_path) -> None:
    import pymupdf

    path = tmp_path / "blank.pdf"
    document = pymupdf.open()
    document.new_page(width=300, height=200)
    document.save(str(path))
    document.close()
    parser = DocumentParser(ocr=_FakeOcr())
    with pymupdf.open(path) as document:
        text, lines = parser._ocr_pdf_page(document[0])
    assert text
    assert lines and lines[0].box == (10, 10, 40, 25)


def test_index_of_clamps_outside_bounds() -> None:
    assert _index_of([0, 10, 20], -5) == 0
    assert _index_of([0, 10, 20], 15) == 1
    assert _index_of([0, 10, 20], 25) == 1


def test_header_rows_accepts_multiline_year_labels() -> None:
    values = [
        [
            None,
            "2011-12\nEstimated\nactual",
            "2012-13\nBudget",
            "2013-14\nForward\nyear 1",
        ],
        ["Revenue from Government", None, None, None],
        ["Appropriations", "19,155", "18,783", "18,648"],
    ]
    assert _header_rows(values, budget=True) == 1


def test_drop_unit_row_keeps_last_label_when_title_and_data_share_row() -> None:
    values = [
        ["", "2011-12", "2012-13"],
        [
            "Program 1.1: Food regulatory\nactivity and services\nRevenue from Government",
            "S'000",
            "$'000",
        ],
        ["Appropriations through the Portfolio", "19,155", "18,783"],
    ]
    out = _drop_unit_row(values)
    assert len(out) == 3
    assert out[1] == ["Revenue from Government", None, None]
    assert out[2] == values[2]


def test_drop_unit_row_removes_single_line_title_unit_row() -> None:
    values = [
        ["", "2011-12", "2012-13"],
        ["Program 1.1: Food regulatory activity", "S'000", "$'000"],
        ["Appropriations through the Portfolio", "19,155", "18,783"],
    ]
    out = _drop_unit_row(values)
    assert out == [values[0], values[2]]


def test_section_rows_merge_between_full_width_rows() -> None:
    values = [
        ["", "A", "B", "C"],
        ["9:30", "x", "y", "z"],
        ["12:00", None, "lunch", None],
        ["14:00", "p", "q", "r"],
        ["17:30", "s", "t", "u"],
        ["19:00", None, "dinner", None],
    ]
    merged = _merge_section_rows(values, header_rows=1, header_cols=1)
    assert len(merged) == 5
    assert merged[2][2] == "lunch"
    assert merged[3][0] == "14:00\n17:30"
    assert merged[3][1] == "p\ns"
    assert merged[4][2] == "dinner"


def test_shaded_grid_ignores_tiny_noise_components(tmp_path) -> None:
    pytest.importorskip("scipy")
    path = tmp_path / "noise.png"
    image = Image.new("RGB", (120, 120), "white")
    pixels = image.load()
    for index in range(0, 120, 2):
        pixels[index, index] = (200, 100, 100)
    image.save(path)
    assert _shaded_grid([], path, merge=True) is None


def test_anchor_grid_uses_header_columns_and_time_rows() -> None:
    lines = [
        OcrLine("时间", (10, 10, 40, 25), 1.0),
        OcrLine("Mon", (100, 10, 140, 25), 1.0),
        OcrLine("Tue", (200, 10, 240, 25), 1.0),
        OcrLine("8:00-8:45", (10, 50, 40, 65), 1.0),
        OcrLine("Math", (100, 50, 140, 65), 1.0),
        OcrLine("Art", (200, 50, 240, 65), 1.0),
        OcrLine("9:00-9:45", (10, 100, 40, 115), 1.0),
        OcrLine("Math", (100, 100, 140, 115), 1.0),
    ]
    result = _anchor_grid(lines)
    assert result is not None
    grid, coverage = result
    assert (grid.n_rows, grid.n_cols) == (3, 3)
    assert grid.header_rows == 1 and grid.header_cols == 1
    assert coverage == 1.0
    by_position = {(cell.r, cell.c): cell for cell in grid.cells}
    assert by_position[(1, 1)].value == "Math"
    assert by_position[(1, 1)].rowspan == 2
    assert by_position[(1, 2)].value == "Art"
    assert (2, 1) not in by_position


def test_anchor_grid_requires_two_time_anchors() -> None:
    lines = [
        OcrLine("时间", (10, 10, 40, 25), 1.0),
        OcrLine("Mon", (100, 10, 140, 25), 1.0),
        OcrLine("Tue", (200, 10, 240, 25), 1.0),
        OcrLine("9:30", (10, 50, 40, 65), 1.0),
        OcrLine("Math", (100, 50, 140, 65), 1.0),
        OcrLine("Art", (200, 50, 240, 65), 1.0),
    ]
    assert _anchor_grid(lines) is None


def _fake_grid(rows: int, cols: int) -> TableGrid:
    return TableGrid(
        n_rows=rows,
        n_cols=cols,
        header_rows=1,
        header_cols=1,
        cells=[
            GridCell(0, 0, "h"),
            GridCell(1, 1, "a"),
            GridCell(2, 2, "b"),
            GridCell(3, 3, "c"),
        ],
    )


def test_parse_grid_prefers_anchor_when_rule_and_box_disagree(monkeypatch) -> None:
    monkeypatch.setattr(grid_module, "_box_grid", lambda *a, **k: _fake_grid(8, 4))
    monkeypatch.setattr(grid_module, "_rule_grid", lambda *a, **k: (_fake_grid(4, 4), 0.9))
    monkeypatch.setattr(grid_module, "_anchor_grid", lambda *a, **k: (_fake_grid(5, 6), 0.95))
    monkeypatch.setattr(grid_module, "_shaded_grid", lambda *a, **k: None)

    grid = parse_grid(
        [OcrLine("x", (0, 0, 10, 10), 1.0)],
        image_path=Path("dummy.png"),
        merge=True,
    )
    assert grid is not None
    assert grid.strategy == "anchor"


def test_parse_grid_keeps_rule_when_rule_and_box_agree(monkeypatch) -> None:
    monkeypatch.setattr(grid_module, "_box_grid", lambda *a, **k: _fake_grid(4, 4))
    monkeypatch.setattr(grid_module, "_rule_grid", lambda *a, **k: (_fake_grid(4, 4), 0.9))
    monkeypatch.setattr(grid_module, "_anchor_grid", lambda *a, **k: (_fake_grid(5, 6), 0.95))
    monkeypatch.setattr(grid_module, "_shaded_grid", lambda *a, **k: None)

    grid = parse_grid(
        [OcrLine("x", (0, 0, 10, 10), 1.0)],
        image_path=Path("dummy.png"),
        merge=True,
    )
    assert grid is not None
    assert grid.strategy == "rule"


def test_box_grid_finds_header_time_column_and_rows() -> None:
    lines = [
        OcrLine("Day 1", (200, 10, 260, 30), 1.0),
        OcrLine("Day 2", (400, 10, 460, 30), 1.0),
        OcrLine("Day 3", (600, 10, 660, 30), 1.0),
        OcrLine("Theme A", (200, 50, 260, 65), 1.0),
        OcrLine("Theme B", (400, 50, 460, 65), 1.0),
        OcrLine("Theme C", (600, 50, 660, 65), 1.0),
        OcrLine("9:30", (50, 100, 100, 115), 1.0),
        OcrLine("long data value one", (200, 100, 300, 115), 1.0),
        OcrLine("long data value two", (400, 100, 500, 115), 1.0),
        OcrLine("long data value three", (600, 100, 700, 115), 1.0),
        OcrLine("12:00", (50, 150, 100, 165), 1.0),
        OcrLine("long data value four", (200, 150, 300, 165), 1.0),
        OcrLine("long data value five", (400, 150, 500, 165), 1.0),
        OcrLine("long data value six", (600, 150, 700, 165), 1.0),
    ]
    grid = parse_grid(lines, image_path=None, merge=False)
    assert grid is not None
    assert (grid.n_rows, grid.n_cols) == (4, 4)
    assert grid.header_rows == 2
    assert grid.header_cols == 1
    assert {cell.value for cell in grid.cells} >= {"Day 1", "9:30", "long data value one"}


def test_image_parser_attaches_table_grid(tmp_path) -> None:
    path = tmp_path / "table.png"
    Image.new("RGB", (300, 200), "white").save(path)
    blocks = ImageParser(ocr=_FakeOcr()).parse(path)
    assert blocks
    grid = blocks[0].metadata.get("table_grid")
    assert grid is not None
    assert (grid["n_rows"], grid["n_cols"]) == (2, 2)
    assert {cell["value"] for cell in grid["cells"]} == {"A", "B", "1", "2"}
    # Region in original-image pixels, plus the size needed to crop it.
    assert grid["bbox"] == [10.0, 10.0, 180.0, 75.0]
    assert grid["image_size"] == [300, 200]
    assert blocks[0].metadata["table_bbox"] == [10.0, 10.0, 180.0, 75.0]
    assert blocks[0].metadata["image_size"] == [300, 200]


def test_image_parser_abstains_when_grid_recovery_fails(tmp_path, monkeypatch) -> None:
    path = tmp_path / "label.png"
    Image.new("RGB", (300, 200), "white").save(path)
    monkeypatch.setattr("knowmcp.parsers.image.parse_grid", lambda *args, **kwargs: None)
    blocks = ImageParser(ocr=_TableLikeOcr()).parse(path)
    quality = blocks[0].metadata["table_quality"]
    assert quality["status"] == "abstain"
    assert quality["reasons"] == ["no_grid"]


def test_image_parser_marks_non_table_image_unknown(tmp_path, monkeypatch) -> None:
    path = tmp_path / "photo.png"
    Image.new("RGB", (300, 200), "white").save(path)
    monkeypatch.setattr("knowmcp.parsers.image.parse_grid", lambda *args, **kwargs: None)
    blocks = ImageParser(ocr=_ProseOcr()).parse(path)
    quality = blocks[0].metadata["table_quality"]
    assert quality["status"] == "unknown"
    assert quality["reasons"] == ["no_table_detected"]
