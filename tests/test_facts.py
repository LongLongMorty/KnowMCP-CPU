"""Tests for cell-level facts extraction."""

from knowmcp.vectorstore.facts import Fact, facts_from_chunk, parse_number


def test_parse_number():
    assert parse_number("123") == 123.0
    assert parse_number("1,234.56") == 1234.56
    assert parse_number("(123)") == -123.0
    assert parse_number("(1,234.56)") == -1234.56
    assert parse_number("12.5%") == 12.5
    assert parse_number("（123）") == -123.0  # CJK parens
    assert parse_number("−456") == -456.0  # unicode minus
    assert parse_number("总资产") is None


def test_facts_from_chunk_table():
    text = (
        "| 账龄 | 期末余额 | 期初余额 |\n"
        "|---|---|---|\n"
        "| 1年以内 | 160,112,139.83 | 180,032,578.58 |\n"
        "| 1-2年 | 14,971,288.67 | 13,088,572.81 |\n"
    )
    metadata = {
        "kind": "table",
        "table_source": "pdf",
        "table_id": "page:2:table:0",
        "page": 2,
        "table_index": 0,
        "table_rows": [5, 7],
        "table_context": {"unit": "元"},
    }
    facts = facts_from_chunk("ch_123", text, metadata)
    assert len(facts) == 4
    f0 = facts[0]
    assert isinstance(f0, Fact)
    assert f0.chunk_id == "ch_123"
    assert f0.page == 2
    assert f0.table_index == 0
    assert f0.table_id == "page:2:table:0"
    assert f0.table_source == "pdf"
    assert f0.sheet is None
    assert f0.row_index == 5
    assert f0.row_label == "1年以内"
    assert f0.col_label == "期末余额"
    assert f0.value_text == "160,112,139.83"
    assert f0.value_num == 160112139.83
    assert f0.unit == "元"


def test_facts_carry_table_quality():
    text = "| 项目 | 金额 |\n|---|---|\n| 收入 | 100 |\n"
    quality = {
        "status": "review",
        "reasons": ["low_row_density"],
        "confidence": 0.79,
        "source": "image_grid",
    }
    metadata = {
        "kind": "table",
        "table_source": "xlsx",
        "table_id": "sheet:库存",
        "table_quality": quality,
        "table_rows": [0, 1],
    }
    [fact] = facts_from_chunk("ch_quality", text, metadata)
    assert fact.table_quality == quality


def test_facts_without_quality_are_none():
    text = "| 项目 | 金额 |\n|---|---|\n| 收入 | 100 |\n"
    metadata = {"kind": "table", "table_source": "pdf", "table_rows": [0, 1]}
    [fact] = facts_from_chunk("ch_old", text, metadata)
    assert fact.table_quality is None


def test_facts_from_chunk_skips_non_table():
    text = "This is plain text."
    metadata = {"kind": "page", "page": 1}
    facts = facts_from_chunk("ch_456", text, metadata)
    assert facts == []


def test_facts_from_chunk_handles_escaped_pipes():
    text = (
        "| Label | Value |\n"
        "|---|---|\n"
        r"| A \| B | 123 |"
    )
    metadata = {"kind": "table", "table_source": "pdf",
                "table_id": "page:1:table:0", "table_rows": [0, 1]}
    facts = facts_from_chunk("ch_789", text, metadata)
    assert len(facts) == 1
    assert facts[0].row_label == "A | B"
    assert facts[0].value_text == "123"


def test_facts_with_row_groups():
    """Group titles prefix data row labels (e.g. '累计折旧/本期计提')."""
    text = (
        "| 项目 | 金额 |\n|---|---|\n"
        "| 二. 累计折旧 | |\n"
        "| 本期计提 | 120.00 |\n"
    )
    meta = {"kind": "table", "table_source": "pdf", "table_id": "page:1:table:0",
            "row_groups": ["累计折旧", "累计折旧"]}
    facts = facts_from_chunk("c1", text, meta)
    assert len(facts) == 1
    assert facts[0].row_label == "累计折旧/本期计提"
    assert facts[0].value_text == "120.00"


def test_facts_with_empty_row_groups():
    """No groups -> row labels unchanged."""
    text = "| 项目 | 金额 |\n|---|---|\n| 本期计提 | 120.00 |\n"
    meta = {"kind": "table", "table_source": "pdf", "table_id": "page:1:table:0"}
    facts = facts_from_chunk("c1", text, meta)
    assert len(facts) == 1
    assert facts[0].row_label == "本期计提"


def test_facts_from_non_pdf_table():
    text = "| 项目 | 说明 |\n|---|---|\n| 收入 | 增长 |\n"
    metadata = {
        "kind": "table",
        "table_source": "docx",
        "table_id": "docx:table:0",
        "table_rows": [0, 1],
    }
    facts = facts_from_chunk("ch_docx", text, metadata)
    assert len(facts) == 1
    fact = facts[0]
    assert fact.table_id == "docx:table:0"
    assert fact.table_source == "docx"
    assert fact.page is None
    assert fact.table_index is None
    assert fact.row_label == "收入"
    assert fact.col_label == "说明"
    assert fact.value_text == "增长"
    assert fact.value_num is None


def test_facts_use_block_row_offset():
    text = "| 项目 | 金额 |\n|---|---|\n| 行一 | 1 |\n| 行二 | 2 |\n"
    metadata = {
        "kind": "table",
        "table_source": "xlsx",
        "table_id": "sheet:库存",
        "sheet": "库存",
        "table_rows": [40, 42],
    }
    facts = facts_from_chunk("ch_xlsx", text, metadata)
    assert [fact.row_index for fact in facts] == [40, 41]
    assert facts[0].sheet == "库存"
