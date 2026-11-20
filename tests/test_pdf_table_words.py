from knowmcp.parsers.pdf_table_words import (
    Cell,
    WordRow,
    cluster_rows,
    column_bounds,
    extract_tables,
    find_regions,
    is_amount,
    split_cells,
)


def test_cluster_rows_y_tolerance():
    # Words with Y within 3.0 should merge, beyond should separate
    words = [
        (10, 10, 20, 12, "A"),  # yc = 11
        (30, 10.5, 40, 12.5, "B"),  # yc = 11.5 -> same row (diff=0.5)
        (50, 15, 60, 17, "C"),  # yc = 16 -> new row (diff=4.5 > 3.0)
    ]
    rows = cluster_rows(words, y_tol=3.0)
    assert len(rows) == 2
    assert [w[2] for w in rows[0].words] == ["A", "B"]
    assert [w[2] for w in rows[1].words] == ["C"]


def test_split_cells_gap():
    row = WordRow(y_center=10, words=[(10, 20, "A"), (22, 30, "B"), (80, 90, "C")])
    split_cells(row, cell_gap=10)
    assert len(row.cells) == 2
    assert row.cells[0].text == "A B"
    assert row.cells[1].text == "C"


def test_is_amount():
    assert is_amount("123") is True
    assert is_amount("1,234.56") is True
    assert is_amount("-456") is True
    assert is_amount("(789)") is True
    assert is_amount("12.5%") is True
    assert is_amount("2024") is False  # bare year
    assert is_amount("2024年") is False
    assert is_amount("总资产") is False


def test_find_regions_header_capture():
    rows = [
        WordRow(10, cells=[Cell(0, 10, "Year"), Cell(20, 30, "2024")]),  # header candidate
        WordRow(20, cells=[Cell(0, 10, "Revenue"), Cell(20, 30, "1000")]),  # data row 1
        WordRow(30, cells=[Cell(0, 10, "Net"), Cell(20, 30, "200")]),  # data row 2
        WordRow(40, cells=[Cell(0, 10, "Total"), Cell(20, 30, "1200")]),  # data row 3
    ]
    regions = find_regions(rows, max_header_rows=3, min_rows=3, max_row_gap=20)
    assert len(regions) == 1
    start, header_end, end = regions[0]
    assert start == 0  # captured the header
    assert header_end == 1
    assert end == 4


def test_column_bounds_channel():
    # Cells at x=[0..10], [50..60], [100..110] -> channels around 30 and 80
    rows = [
        WordRow(10, cells=[Cell(0, 10, "A"), Cell(50, 60, "B"), Cell(100, 110, "C")]),
        WordRow(20, cells=[Cell(1, 11, "D"), Cell(51, 61, "E"), Cell(101, 111, "F")]),
    ]
    bounds = column_bounds(rows, min_channel=4.0)
    assert len(bounds) == 2
    assert 20 < bounds[0] < 45
    assert 65 < bounds[1] < 95


def test_extract_tables_multilevel_header():
    # "2024" spans the two value columns; "Q1"/"Q2" sit under it.
    words = [
        (40, 10, 100, 15, "2024"),
        (40, 20, 60, 25, "Q1"),
        (80, 20, 100, 25, "Q2"),
        (10, 30, 30, 35, "Revenue"), (40, 30, 60, 35, "100"), (80, 30, 100, 35, "120"),
        (10, 40, 30, 45, "Cost"), (40, 40, 60, 45, "50"), (80, 40, 100, 45, "60"),
        (10, 50, 30, 55, "Profit"), (40, 50, 60, 55, "50"), (80, 50, 100, 55, "60"),
    ]
    tables = extract_tables(words, y_tol=3.0, cell_gap=8)
    assert len(tables) == 1
    t = tables[0]
    assert t.n_cols == 3
    assert t.header_rows == 2
    assert t.header == ["", "2024 Q1", "2024 Q2"]
    assert t.rows == [["Revenue", "100", "120"], ["Cost", "50", "60"], ["Profit", "50", "60"]]
    assert t.to_markdown().splitlines()[:3] == [
        "|  | 2024 Q1 | 2024 Q2 |",
        "|---|---|---|",
        "| Revenue | 100 | 120 |",
    ]


def test_title_line_is_not_header():
    # A title starting in the label column must not be folded into the header.
    words = [
        (10, 10, 100, 15, "Income statement"),
        (10, 30, 30, 35, "Revenue"), (40, 30, 60, 35, "100"),
        (10, 40, 30, 45, "Cost"), (40, 40, 60, 45, "50"),
        (10, 50, 30, 55, "Profit"), (40, 50, 60, 55, "50"),
    ]
    tables = extract_tables(words, y_tol=3.0, cell_gap=8)
    assert len(tables) == 1
    assert tables[0].header_rows == 0


def test_prose_page_has_no_table():
    words = [(10, y, 200, y + 5, "plain sentence text") for y in range(10, 100, 10)]
    assert extract_tables(words) == []


def test_table_cells_skips_label_and_empty():
    from knowmcp.parsers.pdf_table_words import PdfTable

    table = PdfTable(
        header=["账龄", "期末余额", "期初余额"],
        rows=[
            ["1年以内", "160,112,139.83", "180,032,578.58"],
            ["", "合计", "14,971,288.67"],  # label shifted right, first cell empty
        ],
        header_rows=1,
    )
    assert list(table.cells()) == [
        (0, 1, "1年以内", "期末余额", "160,112,139.83"),
        (0, 2, "1年以内", "期初余额", "180,032,578.58"),
        (1, 2, "合计", "期初余额", "14,971,288.67"),
    ]
