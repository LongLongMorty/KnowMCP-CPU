from __future__ import annotations

from knowmcp.parsers.document import DocumentParser
from knowmcp.parsers.table_context import (
    annotate_durations,
    document_key,
    extract_table_context,
    looks_like_table,
    render_context_header,
)


def test_chinese_unit_and_footnote() -> None:
    text = (
        "（除特别注明外，金额单位均为人民币元）\n"
        "项目 期末余额\n"
        "注1：公司本期对某公司应收工程款债权重组，减少 508,536.94 元。"
    )
    context = extract_table_context(text)
    assert context is not None
    assert context.unit == "人民币元"
    assert context.currency == "CNY"
    assert any(note.startswith("注1") for note in context.footnotes)


def test_english_in_thousands_and_currency() -> None:
    text = (
        "AS OF DECEMBER 31, 2021 AND 2020 (In Thousands, Except Par Value)\n"
        "$ 1,326,462\n"
        "See accompanying notes to consolidated financial statements."
    )
    context = extract_table_context(text)
    assert context is not None
    assert context.unit == "In Thousands"
    assert context.currency == "USD"
    assert any("See accompanying" in note for note in context.footnotes)


def test_no_context_returns_none() -> None:
    assert extract_table_context("普通段落，没有单位。") is None
    assert extract_table_context("") is None


def test_section_heading_is_not_a_footnote() -> None:
    assert extract_table_context("注释3．应收账款\n项目 期末余额") is None


def test_column_units_from_header() -> None:
    text = "Density g/m3\nViscosity m2 / s\nFreezing point °C\nPrice $"
    context = extract_table_context(text)
    assert context is not None
    assert context.column_units == [
        {"column": "Density", "unit": "g/m³"},
        {"column": "Viscosity", "unit": "m²/s"},
        {"column": "Freezing point", "unit": "°C"},
        {"column": "Price", "unit": "$"},
    ]
    header = render_context_header(context)
    assert "列单位：" in header
    assert "Density=g/m³" in header


def test_render_header_contains_all_parts() -> None:
    context = extract_table_context("单位：万元\n注1：测试说明")
    assert context is not None
    header = render_context_header(context)
    assert header.startswith("[")
    assert "单位：万元" in header
    assert "注：注1：测试说明" in header


def test_render_header_accepts_dict_and_caps_length() -> None:
    header = render_context_header(
        {"unit": "万元", "currency": "CNY", "footnotes": ["注：" + "很长" * 200]}
    )
    assert len(header) <= 240
    assert header.endswith("]")


def test_annotate_durations_range() -> None:
    result = annotate_durations("9:30-12:00")
    assert "150" in result
    assert "分钟" in result


def test_annotate_durations_pair_of_times() -> None:
    result = annotate_durations("9:30\n12:00", pair_times=True)
    assert "150" in result
    assert annotate_durations("21:30", pair_times=True) == "21:30"


def test_annotate_durations_does_not_double() -> None:
    text = "9:30-12:00（150 分钟）"
    assert annotate_durations(text) == text


def test_document_key_requires_company_and_year() -> None:
    assert (
        document_key("新疆东方环宇燃气股份有限公司 2025 年度")
        == "新疆东方环宇燃气股份有限公司|2025"
    )
    assert document_key("没有年份的公司") is None


def test_looks_like_table() -> None:
    assert looks_like_table("项目 期末余额\n1,234.56\n2,345.67\n3,456.78")
    assert not looks_like_table("这是一段叙述文字，只有 2025 年。")


def test_statement_unit_inherited_by_notes_page() -> None:
    parser = DocumentParser()
    statement = (
        "新疆东方环宇燃气股份有限公司 2025 年度\n"
        "（除特别注明外，金额单位均为人民币元）\n"
        "项目 期末余额\n1,234.56"
    )
    notes = "新疆东方环宇燃气股份有限公司 2025 年度\n项目 期末余额\n2,345.67"
    first = parser._table_context_for_page(statement)  # noqa: SLF001
    assert first is not None and first.unit == "人民币元"
    second = parser._table_context_for_page(notes)  # noqa: SLF001
    assert second is not None and second.unit == "人民币元"


def test_statement_unit_inherited_despite_ocr_typo() -> None:
    parser = DocumentParser()
    statement = (
        "新疆东方环宇燃气股份有限公司 2025 年度\n"
        "（除特别注明外，金额单位均为人民币元）\n"
        "项目 期末余额\n1,234.56"
    )
    notes = "新疆东方环字燃气股份有限公司 2025 年度\n项目 期末余额\n2,345.67"
    parser._table_context_for_page(statement)  # noqa: SLF001
    context = parser._table_context_for_page(notes)  # noqa: SLF001
    assert context is not None and context.unit == "人民币元"


def test_narrative_page_does_not_inherit_unit() -> None:
    parser = DocumentParser()
    statement = (
        "新疆东方环宇燃气股份有限公司 2025 年度\n"
        "（除特别注明外，金额单位均为人民币元）\n"
        "项目 期末余额\n1,234.56"
    )
    parser._table_context_for_page(statement)  # noqa: SLF001
    narrative = "新疆东方环宇燃气股份有限公司 2025 年度\n本年度公司经营情况良好。"
    assert parser._table_context_for_page(narrative) is None  # noqa: SLF001
