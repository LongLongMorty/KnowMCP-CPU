"""Tests for financial non-hierarchical conflict cues and clue-slot reservation."""
from __future__ import annotations

import pytest

from knowmcp.indexing.precedence import (
    PrecedenceCues,
    accounting_scope,
    extract_precedence_cues,
    has_override_cue,
)
from knowmcp.models import SearchResult
from knowmcp.parsers.base import TextBlock
from knowmcp.services.retrieval import RetrievalService


def _blocks(text: str) -> list[TextBlock]:
    return [TextBlock(text=text)]


# ── Audit-status extraction ──────────────────────────────────────────────────

def test_unaudited_flag():
    text = "本报告所载财务数据未经审计，以最终经审计的年报为准。"
    cues = extract_precedence_cues(_blocks(text))
    assert "未经审计" in cues.audit_cues

def test_unaudited_does_not_double_report_audited():
    # "未经审计" contains the substring "经审计"; only "未经审计" should appear.
    text = "本业绩快报数据未经审计，仅供参考。"
    cues = extract_precedence_cues(_blocks(text))
    assert "未经审计" in cues.audit_cues
    assert "经审计" not in cues.audit_cues

def test_restatement_flag():
    text = "本公告对前期会计差错更正，追溯重述2023年营业收入为32.5亿元。"
    cues = extract_precedence_cues(_blocks(text))
    assert any(c in ("会计差错更正", "追溯重述") for c in cues.audit_cues)

def test_restatement_has_override_cue():
    meta = {"precedence": {"audit_cues": ["追溯重述"], "priority_clause": None,
                           "deprecates": [], "time_window": None}}
    assert has_override_cue(meta)

def test_audited_annual_report():
    text = "本年度报告已经审计，出具了标准无保留意见审计报告。"
    cues = extract_precedence_cues(_blocks(text))
    assert "标准无保留意见" in cues.audit_cues or "经审计" in cues.audit_cues


# ── Accounting scope (chunk-level) ───────────────────────────────────────────

def test_consolidated_scope():
    assert "合并" in accounting_scope("合并利润表（单位：千元）")

def test_parent_scope():
    assert "母公司" in accounting_scope("母公司资产负债表摘要")

def test_no_false_positive_on_merger_text():
    # "企业合并" and "合并范围" must not tag a chunk as consolidated-statement
    assert accounting_scope("本年度完成企业合并，纳入合并范围的子公司共18家。") == []

def test_deductions_flag():
    assert "扣非" in accounting_scope("扣除非经常性损益后每股收益为0.42元")

def test_multiple_scopes_coexist():
    text = "合并资产负债表    母公司资产负债表"
    scopes = accounting_scope(text)
    assert "合并" in scopes and "母公司" in scopes


# ── Marketing-material disclaimer ────────────────────────────────────────────

def test_fund_marketing_disclaimer():
    text = "本材料不构成投资建议，具体以基金合同、招募说明书为准。"
    cues = extract_precedence_cues(_blocks(text))
    assert cues.disclaimer_clause is not None

def test_fund_doc_type_keywords():
    for kw in ("基金合同", "招募说明书", "宣传推介材料", "业绩快报", "更正公告"):
        cues = extract_precedence_cues(_blocks(kw))
        assert kw in cues.doc_type_keywords, f"{kw} not detected"


# ── Clue Diversity Slots (retrieval reservation) ─────────────────────────────

def _make_result(rank: int, source: str, has_cue: bool = False) -> SearchResult:
    meta: dict = {}
    if has_cue:
        meta["precedence"] = {"priority_clause": "以本公告为准", "deprecates": [],
                              "time_window": None, "audit_cues": []}
    return SearchResult(
        id=f"c{rank}", collection="test", source_path=source, relative_path=source,
        content_type="markdown", chunk_index=rank, text=f"chunk {rank}",
        score=1.0 / rank, metadata=meta,
    )


def _svc(clue_slots: int) -> RetrievalService:
    """Return a service stub that only exposes _reserve_clue_slots."""
    from knowmcp.rerank import NoopReranker
    class FakeEmb:
        def encode(self, *a, **kw): ...
    class FakeStore:
        def search(self, *a, **kw): return []
    svc = RetrievalService.__new__(RetrievalService)
    svc._clue_slots = clue_slots
    return svc


def test_no_boost_when_clue_slots_zero():
    svc = _svc(0)
    head = [_make_result(i, f"doc{i}") for i in range(1, 6)]
    tail = [_make_result(10, "cue_doc", has_cue=True)]
    combined = head + tail
    result = svc._reserve_clue_slots(combined, 5)
    assert result[4].id == "c5"           # unchanged

def test_cue_chunk_promoted_into_last_slot():
    svc = _svc(1)
    head = [_make_result(i, f"doc{i}") for i in range(1, 6)]   # no cues
    tail = [_make_result(10, "cue_doc", has_cue=True)]
    combined = head + tail
    result = svc._reserve_clue_slots(combined, 5)
    assert result[4].source_path == "cue_doc"
    assert result[4].matched_by == "clue_promoted"

def test_top_rank_never_displaced():
    svc = _svc(1)
    head = [_make_result(i, f"doc{i}") for i in range(1, 6)]
    tail = [_make_result(10, "cue_doc", has_cue=True)]
    combined = head + tail
    result = svc._reserve_clue_slots(combined, 5)
    assert result[0].id == "c1"           # top result untouched

def test_no_promotion_when_cue_already_in_head():
    svc = _svc(1)
    head = [_make_result(1, "cue_doc", has_cue=True),
            *(_make_result(i, f"doc{i}") for i in range(2, 6))]
    tail = [_make_result(10, "other_cue", has_cue=True)]
    combined = head + tail
    result = svc._reserve_clue_slots(combined, 5)
    assert all(r.matched_by != "clue_promoted" for r in result[:5])

def test_no_duplicate_source_promotion():
    svc = _svc(2)
    head = [_make_result(i, f"doc{i}") for i in range(1, 6)]
    # Same source appears twice in tail — only one should be promoted.
    tail = [_make_result(10, "cue_doc", has_cue=True),
            _make_result(11, "cue_doc", has_cue=True)]
    combined = head + tail
    result = svc._reserve_clue_slots(combined, 5)
    promoted = [r for r in result[:5] if r.matched_by == "clue_promoted"]
    assert len(promoted) == 1
