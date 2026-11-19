from __future__ import annotations

from PIL import Image

from knowmcp.ocr.base import OcrLine
from knowmcp.ocr.grid import _index_of, _merge_section_rows, parse_grid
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


def test_index_of_clamps_outside_bounds() -> None:
    assert _index_of([0, 10, 20], -5) == 0
    assert _index_of([0, 10, 20], 15) == 1
    assert _index_of([0, 10, 20], 25) == 1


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
