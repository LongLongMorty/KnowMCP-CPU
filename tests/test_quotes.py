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


def test_select_quote_trims_long_span() -> None:
    text = "| a | b |\n|---|---|\n" + "x" * 400
    picked = select_quote(text, "xxxx", max_chars=50)
    assert picked is not None
    quote, start, end = picked
    assert len(quote) == 50
    assert text[start:end] == quote
