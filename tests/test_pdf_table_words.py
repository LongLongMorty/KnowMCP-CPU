from knowmcp.parsers.pdf_table_words import (
    Cell,
    WordRow,
    cluster_rows,
    column_bounds,
    extract_tables,
    find_regions,
    is_amount,
    merge_wrapped,
    raw_lines,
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


def test_raw_lines_filters_bbox_and_keeps_reading_order():
    words = [
        (40, 10, 60, 15, "100"),
        (10, 10, 30, 15, "Revenue"),
        (10, 30, 30, 35, "Cost"),
        (40, 30, 60, 35, "50"),
        (200, 10, 220, 15, "Outside"),
    ]
    assert raw_lines(words, bbox=(0, 0, 100, 40)) == ["Revenue 100", "Cost 50"]


def test_merge_wrapped_keeps_adjacent_amount_rows():
    # Tight financial rows: merging them concatenates two statements.
    rows = [
        WordRow(y_center=10, words=[(10, 20, "Revenue"), (30, 40, "100")]),
        WordRow(y_center=14, words=[(10, 20, "Cost"), (30, 40, "50")]),
    ]
    assert len(merge_wrapped(rows, max_gap=8)) == 2


def test_merge_wrapped_merges_header_line_into_row():
    rows = [
        WordRow(y_center=10, words=[(10, 20, "2024")]),
        WordRow(y_center=14, words=[(10, 20, "Revenue"), (30, 40, "100")]),
    ]
    merged = merge_wrapped(rows, max_gap=8)
    assert len(merged) == 1
    assert [word[2] for word in merged[0].words] == ["2024", "Revenue", "100"]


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


def test_row_groups_chinese_numbering():
    """Section rows with Chinese numbering ('二.') group subsequent rows."""
    from knowmcp.parsers.pdf_table_words import row_groups
    body = [
        ["二. 累计折旧", ""],
        ["本期计提", "120.00"],
        ["本期减少", "10.00"],
    ]
    groups = row_groups(body)
    assert groups == ["累计折旧", "累计折旧", "累计折旧"]


def test_row_groups_continuation_row():
    """Short CJK row after numbered section joins the group name."""
    from knowmcp.parsers.pdf_table_words import row_groups
    body = [
        ["二. 累计", ""],
        ["折旧", ""],
        ["本期计提", "120.00"],
    ]
    groups = row_groups(body)
    assert groups == ["累计", "累计折旧", "累计折旧"]


def test_row_groups_col0_layout():
    """Group-column layout: col0 empty, labels in col1, groups in col0."""
    from knowmcp.parsers.pdf_table_words import row_groups
    body = [
        ["应收账款", ""],
        ["", "公司A", "100.00"],
        ["", "公司B", "200.00"],
        ["其他应收款", ""],
        ["", "公司C", "50.00"],
    ]
    groups = row_groups(body, lead="")
    assert groups == ["应收账款", "应收账款", "应收账款", "其他应收款", "其他应收款"]


def test_row_groups_with_lead():
    """Lead group from cross-page carry applies until first numbered group."""
    from knowmcp.parsers.pdf_table_words import row_groups
    body = [
        ["1．期初余额", "100.00"],
        ["2．本期增加", "20.00"],
        ["二. 累计折旧", ""],
        ["本期计提", "30.00"],
    ]
    groups = row_groups(body, lead="账面原值")
    assert groups == ["账面原值", "账面原值", "累计折旧", "累计折旧"]


def test_trailing_group_detects_dangling_section():
    """Page ending with header + numbered group row returns the group title."""
    from knowmcp.parsers.pdf_table_words import trailing_group
    # Simulate words: header row + "一. 账面" + "原值" (continuation)
    words = [
        # Row pitch 20 > cell_gap 8, so rows are not merged as wrapped text;
        # "一." and "账面" are 3 apart, so they form one cell.
        (50, 100, 70, 108, "项目"),
        (150, 100, 200, 108, "房屋建筑物"),
        (250, 100, 270, 108, "合计"),
        (50, 120, 60, 128, "一."),
        (63, 120, 80, 128, "账面"),
        (50, 140, 67, 148, "原值"),
    ]
    title = trailing_group(words, y_tol=3.0, cell_gap=8.0)
    assert title == "账面原值"


def test_trailing_group_rejects_data_rows():
    """No group returned when data rows (with values) follow the label."""
    from knowmcp.parsers.pdf_table_words import trailing_group
    words = [
        (50, 100, 70, 108, "项目"),
        (150, 100, 170, 108, "金额"),
        (50, 120, 60, 128, "二."),
        (63, 120, 80, 128, "累计"),
        (50, 140, 84, 148, "本期计提"),
        (150, 140, 180, 148, "120.00"),
    ]
    title = trailing_group(words, y_tol=3.0, cell_gap=8.0)
    assert title == ""


def _group_column_words(title_y: float):
    """008.pdf layout: group titles in col 0, data labels in col 1, pitch 20.

    "应收账款" sits at ``title_y`` above the table; "其他应收款" is a second
    group row inside the body.
    """
    words = [(50, title_y, 90, title_y + 8, "应收账款")]
    body = (("公司A", "100.00"), ("公司B", "200.00"), None, ("公司C", "300.00"))
    for k, item in enumerate(body):
        y = 100 + 20 * k
        if item is None:
            words.append((50, y, 95, y + 8, "其他应收款"))
        else:
            words += [(120, y, 150, y + 8, item[0]), (250, y, 280, y + 8, item[1])]
    return words


def test_lead_group_above_group_column_table():
    from knowmcp.parsers.pdf_table_words import extract_tables
    [table] = extract_tables(_group_column_words(80), cell_gap=8.0)
    assert table.row_groups == ["应收账款", "应收账款", "其他应收款", "其他应收款"]


def test_lead_group_too_far_above_is_ignored():
    from knowmcp.parsers.pdf_table_words import extract_tables
    # 100 above the first row = 5x the pitch, beyond the 3x tolerance.
    [table] = extract_tables(_group_column_words(0), cell_gap=8.0)
    assert table.row_groups == ["", "", "其他应收款", "其他应收款"]


def test_text_above_bbox_stops_at_previous_table():
    from knowmcp.parsers.pdf_table_words import text_above_bbox

    words = [
        (10, 10, 60, 20, "页眉", 0, 0),
        (10, 40, 60, 50, "表一单元", 1, 0),   # inside table 1
        (10, 70, 60, 80, "应收账款", 2, 0),   # between tables
        (10, 85, 60, 95, "单位：元", 2, 1),
        (10, 120, 60, 130, "表二单元", 3, 0),  # inside table 2
    ]
    t1 = (5, 35, 100, 55)
    t2 = (5, 115, 100, 135)
    assert text_above_bbox(words, t2, 200, [t1, t2]) == "应收账款\n单位：元"
    assert text_above_bbox(words, t1, 200, [t1, t2]) == "页眉"
    assert text_above_bbox(words, t2, 4, [t1, t2]) == "单位：元"
