from __future__ import annotations

from knowmcp.parsers.table_context import extract_table_context, render_context_header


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
