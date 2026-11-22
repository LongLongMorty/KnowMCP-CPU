"""Unit tests for document precedence cue extraction."""
from __future__ import annotations

import pytest

from knowmcp.indexing.precedence import PrecedenceCues, extract_precedence_cues
from knowmcp.parsers.base import TextBlock


def _blocks(text: str) -> list[TextBlock]:
    return [TextBlock(text=text)]


def test_empty_document_is_empty():
    cues = extract_precedence_cues(_blocks(""))
    assert cues.is_empty()


def test_date_priority_order():
    # 生效日期 takes priority over 签订日期
    text = "签订日期：2024-01-10\n生效日期：2024-02-01"
    cues = extract_precedence_cues(_blocks(text))
    assert cues.date_field_name == "生效日期"
    assert cues.date_field_value == "2024-02-01"


def test_date_chinese_format():
    text = "生效日期：2025年01月01日"
    cues = extract_precedence_cues(_blocks(text))
    assert cues.date_field_value == "2025-01-01"


def test_date_stripped_from_bold_markdown():
    # ** markers must be stripped before date matching
    text = "**生效日期**：2025年03月01日"
    cues = extract_precedence_cues(_blocks(text))
    assert cues.date_field_value == "2025-03-01"


def test_deprecates_title_before_verb():
    # doc_02 pattern: 《title》(id)… 全案废止
    text = "原《集团员工国内差旅管理办法（2023年修订版）》（XTD-ADM-2023-088）自本办法生效之日起全案废止。"
    cues = extract_precedence_cues(_blocks(text))
    assert any("XTD-ADM-2023-088" in d for d in cues.deprecates)
    assert any("集团员工国内差旅管理办法" in d for d in cues.deprecates)


def test_priority_clause_extracted():
    text = "本补充协议与主合同条款存在任何不一致时，以本补充协议为准。"
    cues = extract_precedence_cues(_blocks(text))
    assert cues.priority_clause is not None
    assert "以本补充协议为准" in cues.priority_clause


def test_disclaimer_clause_extracted():
    text = "本FAQ仅供新人快捷参考，具体以正式制度文件为准。"
    cues = extract_precedence_cues(_blocks(text))
    assert cues.disclaimer_clause is not None


def test_time_window_extracted():
    text = "生效时间窗口：2026年11月10日 20:00:00 至 2026年11月11日 23:59:59"
    cues = extract_precedence_cues(_blocks(text))
    assert cues.time_window is not None
    start, end = cues.time_window
    assert start == "2026-11-10T20:00:00"
    assert end == "2026-11-11T23:59:59"


def test_time_window_without_seconds():
    text = "活动时间：2026年05月31日 20:00 至 2026年06月20日 23:59"
    cues = extract_precedence_cues(_blocks(text))
    assert cues.time_window is not None
    start, end = cues.time_window
    assert start.startswith("2026-05-31T20:00")
    assert end.startswith("2026-06-20T23:59")


def test_doc_type_keywords():
    text = "本文件为正式规章制度红头文件，适用于全体员工。"
    cues = extract_precedence_cues(_blocks(text))
    assert "正式规章" in cues.doc_type_keywords
    assert "红头文件" in cues.doc_type_keywords


def test_scope_keywords():
    text = "适用范围：集团总部及所有境内全资、控股子公司员工"
    cues = extract_precedence_cues(_blocks(text))
    assert any("集团总部" in k for k in cues.scope_keywords)


def test_doc_nature_extracted():
    text = "文档性质：内部操作指引与宣讲参考（非正式红头制度）"
    cues = extract_precedence_cues(_blocks(text))
    assert cues.doc_nature is not None
    assert "非正式" in cues.doc_nature


def test_precedence_cues_to_dict():
    cues = PrecedenceCues(date_field_value="2025-01-01", doc_type_keywords=["FAQ"])
    d = cues.to_dict()
    assert d["date_field_value"] == "2025-01-01"
    assert d["doc_type_keywords"] == ["FAQ"]


def test_is_empty_true():
    assert PrecedenceCues().is_empty()


def test_is_empty_false():
    assert not PrecedenceCues(date_field_value="2025-01-01").is_empty()
