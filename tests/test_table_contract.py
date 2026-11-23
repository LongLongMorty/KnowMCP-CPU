from __future__ import annotations

from knowmcp.parsers.table_contract import (
    TABLE_KIND,
    is_table_metadata,
    make_table_metadata,
    markdown_cell,
    normalize_table,
    render_markdown_table,
    table_row_range,
)


def test_is_table_metadata_accepts_new_and_legacy_kinds():
    assert is_table_metadata({"kind": TABLE_KIND})
    assert is_table_metadata({"kind": "pdf_table"})
    assert is_table_metadata({"kind": "table"})
    assert is_table_metadata({"kind": "sheet"})
    assert not is_table_metadata({"kind": "page"})
    assert not is_table_metadata({})


def test_markdown_cell_escapes_pipes_and_collapses_whitespace():
    assert markdown_cell(None) == ""
    assert markdown_cell(0) == "0"
    assert markdown_cell("  a\n b\tc  ") == "a b c"
    assert markdown_cell("A | B") == r"A \| B"


def test_normalize_table_pads_ragged_rows_without_dropping_extra_cells():
    header, rows = normalize_table(["A", "B"], [["1"], ["2", "3", "4"]])
    assert header == ["A", "B", ""]
    assert rows == [["1", "", ""], ["2", "3", "4"]]


def test_normalize_table_returns_empty_for_empty_header_and_rows():
    assert normalize_table([], []) == ([], [])


def test_render_markdown_table_prefix_and_empty_rows():
    text, header = render_markdown_table(["项目", "期末"], [["合计", "1,000"]])
    assert header == "| 项目 | 期末 |\n|---|---|"
    assert text.startswith(header)
    assert text == f"{header}\n| 合计 | 1,000 |"

    empty_text, empty_header = render_markdown_table(["项目", "期末"], [])
    assert empty_text == empty_header == "| 项目 | 期末 |\n|---|---|"


def test_render_markdown_table_without_columns_is_empty():
    assert render_markdown_table([], [["x"]]) == ("", "")


def test_render_markdown_table_escapes_pipe_in_cell():
    text, _ = render_markdown_table(["A"], [["x | y"]])
    assert text.endswith("| x \\| y |")


def test_make_table_metadata_has_common_fields():
    meta = make_table_metadata(
        table_source="docx",
        table_id="docx:table:0",
        table_index=0,
        table_header="| A |\n|---|",
        table_columns=1,
        table_rows=table_row_range(start=10, count=2),
        table_lead="Section A",
    )
    assert meta["kind"] == "table"
    assert meta["table_source"] == "docx"
    assert meta["table_id"] == "docx:table:0"
    assert meta["table_index"] == 0
    assert meta["table_columns"] == 1
    assert meta["table_rows"] == [10, 12]
    assert meta["table_lead"] == "Section A"
    assert meta["table_header_rows"] == 1


def test_table_row_range_never_goes_backwards():
    assert table_row_range(start=0, count=3) == [0, 3]
    assert table_row_range(start=5, count=0) == [5, 5]
    assert table_row_range(start=5, count=-2) == [5, 5]
