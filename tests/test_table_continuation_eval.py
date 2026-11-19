from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

from table_continuation_eval import baseline, fixed, merge  # noqa: E402, I001


HEADER = ["", "序号", "公司名称", "业务及AI创新点"]


def _grids() -> list[list[list[str]]]:
    return [
        [HEADER, ["第一类", "1", "A", "x"], ["", "2", "B", "y"]],
        [HEADER, ["第二类", "3", "C", "z"]],
    ]


def test_merge_drops_repeated_header_and_fills_sections() -> None:
    merged = merge(_grids(), HEADER)
    assert len(merged) == 3
    assert merged[0][0] == "第一类"
    assert merged[1][0] == "第一类"  # forward-filled
    assert merged[2][0] == "第二类"


def test_baseline_counts_pages_as_tables() -> None:
    result = baseline(_grids(), HEADER)
    assert result["tables"] == 2
    assert result["rows"] == 3
    assert result["row_index_continuity"] is False
    assert result["section_fill_rate"] == 2 / 3
    assert result["header_pages"] == 2


def test_merge_produces_one_continuous_table() -> None:
    result = fixed(_grids(), HEADER)
    assert result["tables"] == 1
    assert result["rows"] == 3
    assert result["row_index_continuity"] is True
    assert result["section_fill_rate"] == 1.0
    assert result["seq_continuity"] is True
