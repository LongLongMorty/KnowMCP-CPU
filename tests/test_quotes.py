from __future__ import annotations

from knowmcp.quotes import query_terms, select_quote


def test_query_terms_splits_cjk_into_bigrams() -> None:
    terms = query_terms("本期计提 bad debt")
    assert "本期" in terms and "期计" in terms and "计提" in terms
    assert "bad" in terms and "debt" in terms


def test_select_quote_prefers_matching_table_row() -> None:
    text = "| 项目 | 金额 |\n|---|---|\n| 收入 | 100 |\n| 成本 | 60 |"
    picked = select_quote(text, "成本 金额")
    assert picked is not None
    quote, start, end = picked
    assert quote == "| 成本 | 60 |"
    assert text[start:end] == quote


def test_select_quote_handles_chinese_sentences() -> None:
    text = "公司经营稳定。本期计提坏账准备 12,851,007.45 元。下一步继续。"
    picked = select_quote(text, "坏账准备")
    assert picked is not None
    quote, start, end = picked
    assert "坏账准备" in quote
    assert text[start:end] == quote


def test_select_quote_returns_none_without_match() -> None:
    assert select_quote("hello world", "xyz") is None
    assert select_quote("", "abc") is None


def test_select_quote_joins_hard_wrapped_pdf_lines() -> None:
    text = "单项计提坏账准备的应收\n账款余额为 100 元。\n下一句。"
    picked = select_quote(text, "应收账款余额")
    assert picked is not None
    quote, start, end = picked
    assert text[start:end] == quote
    assert "应收账款余额" in quote.replace("\n", "")


def test_select_quote_does_not_join_table_rows() -> None:
    text = "| 项目 | 金额 |\n|---|---|\n| 收入 |\n| 100 |"
    picked = select_quote(text, "收入")
    assert picked is not None
    assert picked[0] == "| 收入 |"


def test_select_quote_keeps_tabular_rows_apart() -> None:
    text = (
        "资产  附注五  期末余额\n"
        "货币资金  注释1  324,240,761.28  389,165,885.12"
    )
    picked = select_quote(text, "324,240,761.28")
    assert picked is not None
    assert picked[0].startswith("货币资金")
    assert "\n" not in picked[0]


def test_select_quote_prefers_numeric_row_in_tabular_text() -> None:
    text = "资产  附注五  期末余额\n应收账款  注释3  168,038,519.79"
    picked = select_quote(text, "应收账款 期末余额")
    assert picked is not None
    assert picked[0].startswith("应收账款")


def test_select_quote_keeps_short_cell_lines_apart() -> None:
    text = "类别\n期初余额\n期末余额\n单项计提坏账准备的应收账款"
    picked = select_quote(text, "应收账款")
    assert picked is not None
    assert "\n" not in picked[0]


def test_select_quote_does_not_join_uppercase_sentence() -> None:
    text = "a line without punctuation\nSecond sentence starts here."
    picked = select_quote(text, "Second")
    assert picked is not None
    quote, start, end = picked
    assert quote == "Second sentence starts here."
    assert text[start:end] == quote


def test_select_quote_does_not_join_list_items() -> None:
    text = "Intro line\n- item one\n- item two"
    picked = select_quote(text, "item two")
    assert picked is not None
    assert picked[0] == "- item two"


def test_select_quote_prefers_rare_term_over_common() -> None:
    # "公司" appears in two spans; "坏账" only in the middle one.
    text = "公司经营稳定。本期计提坏账 100 元。公司现金流为正。"
    picked = select_quote(text, "公司 坏账")
    assert picked is not None
    assert picked[0] == "本期计提坏账 100 元。"


def test_select_quote_trims_long_span() -> None:
    text = "| a | b |\n|---|---|\n" + "x" * 400
    picked = select_quote(text, "xxxx", max_chars=50)
    assert picked is not None
    quote, start, end = picked
    assert len(quote) == 50
    assert text[start:end] == quote
