from __future__ import annotations

from knowmcp.quality import assess_text

# Characters that PDF fonts without a ToUnicode CMap tend to produce.
MOJIBAKE = "ʕಂৌਕ༟ࣘڝൗᏐ˹ୃවՎ"


def test_clean_chinese_is_not_garbled() -> None:
    text = "中国的猪育种研究现状与发展趋势。本文讨论了遗传评估与联合育种。"
    result = assess_text(text)
    assert result["garbled"] is False


def test_clean_english_is_not_garbled() -> None:
    text = "KnowMCP is a local-first knowledge base exposed over MCP."
    assert assess_text(text)["garbled"] is False


def test_mojibake_is_flagged() -> None:
    result = assess_text(MOJIBAKE * 4)
    assert result["suspicious_ratio"] > 0.15
    assert result["garbled"] is True


def test_replacement_characters_are_flagged() -> None:
    result = assess_text("\ufffd" * 20 + "normal text after the damage")
    assert result["garbled"] is True


def test_short_text_is_never_flagged() -> None:
    assert assess_text("ʕಂ")["garbled"] is False


def test_pipeline_flags_low_quality_file(app, tmp_path) -> None:
    root = tmp_path / "corpus"
    root.mkdir()
    (root / "broken.txt").write_text(MOJIBAKE * 6, encoding="utf-8")
    stats = app.pipeline.index_path("quality", root)
    assert stats.files_indexed == 1
    assert stats.low_quality_files == ["broken.txt"]


def test_pipeline_does_not_flag_normal_file(app, corpus) -> None:
    stats = app.pipeline.index_path("quality", corpus)
    assert stats.low_quality_files == []
