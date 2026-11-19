from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

from table_context_eval import attachment, context_header  # noqa: E402, I001


GOLD = {
    "table_id": "t",
    "title": "CONSOLIDATED BALANCE SHEETS",
    "unit": "In Thousands",
    "currency": "USD",
    "currency_markers": ["USD"],
    "footnotes": [{"marker": "", "text": "See accompanying notes.", "target": "table"}],
}


def test_baseline_rates_count_chunks_not_pages() -> None:
    chunks = ["In Thousands ...", "plain data", "See accompanying notes."]
    result = attachment(chunks, GOLD)
    assert result["chunks"] == 3
    assert result["unit_rate"] == 1 / 3
    assert result["currency_rate"] == 0.0
    assert result["footnote_rate"] == 1 / 3
    assert result["all_rate"] == 0.0


def test_context_header_attaches_every_chunk() -> None:
    chunks = ["In Thousands ...", "plain data", "See accompanying notes."]
    header = context_header(GOLD)
    assert "In Thousands" in header and "USD" in header
    result = attachment(chunks, GOLD, header)
    assert result["unit_rate"] == 1.0
    assert result["currency_rate"] == 1.0
    assert result["footnote_rate"] == 1.0
    assert result["all_rate"] == 1.0
    assert result["table_level"] is True


def test_dollar_sign_is_not_a_currency_declaration() -> None:
    result = attachment(["$ 1,326,462"], GOLD)
    assert result["currency_rate"] == 0.0


def test_column_units_are_counted_per_chunk() -> None:
    gold = {
        "table_id": "t",
        "title": "Catalog",
        "column_units": [
            {"column": "Density", "unit": "g/m³", "markers": ["g/m3"]},
            {"column": "Price", "unit": "$", "markers": ["$"]},
        ],
    }
    chunks = ["Density g/m3 Price $", "plain data", "more data"]
    result = attachment(chunks, gold)
    assert result["column_rates"] == {"Density": 1 / 3, "Price": 1 / 3}
    assert result["all_columns_rate"] == 1 / 3
    assert result["all_rate"] == 1 / 3
    fixed = attachment(chunks, gold, context_header(gold))
    assert fixed["all_columns_rate"] == 1.0
    assert fixed["all_rate"] == 1.0
