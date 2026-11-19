from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

from table_noise_eval import evaluate, levenshtein  # noqa: E402, I001


def test_levenshtein() -> None:
    assert levenshtein("123456", "123456") == 0
    assert levenshtein("123456", "123457") == 1
    assert levenshtein("123456", "12345") == 1


def test_value_and_noise_metrics() -> None:
    gold = {"table_id": "t", "values": ["1,234.56", "99"]}
    result = evaluate(gold, "1,234.56 ⇩ 99")
    assert result["value_recall"] == 1.0
    assert result["value_exact_rate"] == 1.0
    assert result["mean_value_digit_cer"] == 0.0
    assert result["noise_tokens"] == 1
    assert result["header_noise"] == 1


def test_dates_are_not_numeric_cells() -> None:
    gold = {"table_id": "t", "values": ["1,234.56"]}
    result = evaluate(gold, "1,234.56 2025年12月31日")
    assert result["numeric_token_purity"] == 1.0
