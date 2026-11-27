from __future__ import annotations

from knowmcp.table_claims import TableCell, TableClaim, assess_table_claim


def _cell(
    value: str,
    *,
    table_id: str = "t1",
    row: str = "营业收入",
    col: str = "2025年",
    quality: str = "ok",
) -> TableCell:
    return TableCell(
        table_id=table_id,
        row_label=row,
        col_label=col,
        value_text=value,
        table_quality={"status": quality} if quality else None,
        chunk_id="chunk-1",
        source_path="table.md",
        page=1,
    )


def test_table_claim_matches_ok_cell() -> None:
    result = assess_table_claim(
        "2025年营业收入为 12.3 亿元。",
        TableClaim(row="营业收入", col="2025年", value="12.3亿元"),
        [_cell("12.3亿元")],
    )
    assert result["status"] == "supported"
    assert result["reason"] is None
    assert result["table_check"]["value"] == "12.3亿元"
    assert result["table_check"]["table_quality"]["status"] == "ok"


def test_table_claim_uses_text_when_value_is_omitted() -> None:
    result = assess_table_claim(
        "2025年营业收入为 12.3 亿元。",
        TableClaim(row="营业收入", col="2025年"),
        [_cell("12.3亿元")],
    )
    assert result["status"] == "supported"


def test_table_claim_value_mismatch() -> None:
    result = assess_table_claim(
        "2025年营业收入为 13 亿元。",
        TableClaim(row="营业收入", col="2025年", value="13亿元"),
        [_cell("12.3亿元")],
    )
    assert result["status"] == "unsupported"
    assert result["reason"] == "cell_value_mismatch"
    assert result["missing_numbers"] == ["13"]


def test_table_claim_unit_mismatch() -> None:
    result = assess_table_claim(
        "2025年营业收入为 12.3 万元。",
        TableClaim(row="营业收入", col="2025年", value="12.3万元"),
        [_cell("12.3亿元")],
    )
    assert result["status"] == "unsupported"
    assert result["reason"] == "unit_mismatch"
    assert result["unit_mismatches"][0]["claim_units"] == ["CNY:10000"]


def test_table_claim_review_is_partial() -> None:
    result = assess_table_claim(
        "2025年营业收入为 12.3 亿元。",
        TableClaim(row="营业收入", col="2025年", value="12.3亿元"),
        [_cell("12.3亿元", quality="review")],
    )
    assert result["status"] == "partial"
    assert result["reason"] == "table_quality_review"


def test_table_claim_abstain_is_unsupported() -> None:
    result = assess_table_claim(
        "2025年营业收入为 12.3 亿元。",
        TableClaim(row="营业收入", col="2025年", value="12.3亿元"),
        [_cell("12.3亿元", quality="abstain")],
    )
    assert result["status"] == "unsupported"
    assert result["reason"] == "table_quality_abstain"


def test_table_claim_unknown_quality_is_partial() -> None:
    result = assess_table_claim(
        "2025年营业收入为 12.3 亿元。",
        TableClaim(row="营业收入", col="2025年", value="12.3亿元"),
        [_cell("12.3亿元", quality="")],
    )
    assert result["status"] == "partial"
    assert result["reason"] == "table_quality_unknown"


def test_table_claim_cell_not_found() -> None:
    result = assess_table_claim(
        "2025年营业收入为 12.3 亿元。",
        TableClaim(row="营业收入", col="2025年", value="12.3亿元"),
        [],
    )
    assert result["status"] == "unsupported"
    assert result["reason"] == "cell_not_found"


def test_table_claim_ambiguous_cell() -> None:
    result = assess_table_claim(
        "2025年营业收入为 12.3 亿元。",
        TableClaim(row="营业收入", col="2025年", value="12.3亿元"),
        [_cell("12.3亿元"), _cell("99亿元")],
    )
    assert result["status"] == "partial"
    assert result["reason"] == "ambiguous_cell"


def test_table_claim_ambiguous_table() -> None:
    result = assess_table_claim(
        "2025年营业收入为 12.3 亿元。",
        TableClaim(row="营业收入", col="2025年", value="12.3亿元"),
        [_cell("12.3亿元", table_id="t1"), _cell("99亿元", table_id="t2")],
    )
    assert result["status"] == "partial"
    assert result["reason"] == "ambiguous_table"


def test_table_claim_filters_explicit_table_id() -> None:
    result = assess_table_claim(
        "2025年营业收入为 12.3 亿元。",
        TableClaim(
            row="营业收入", col="2025年", table_id="t1", value="12.3亿元"
        ),
        [_cell("12.3亿元", table_id="t1"), _cell("99亿元", table_id="t2")],
    )
    assert result["status"] == "supported"
    assert result["table_check"]["matched_table_id"] == "t1"


def test_short_numeric_cell_does_not_match_longer_number() -> None:
    result = assess_table_claim(
        "2018年营业收入为 18 亿元。",
        TableClaim(row="营业收入", col="2025年"),
        [_cell("8")],
    )
    assert result["status"] == "unsupported"
    assert result["reason"] == "cell_value_mismatch"


def test_table_claim_multiline_text_value() -> None:
    result = assess_table_claim(
        "行「9:30-12:00」、列「Day 4」对应的值是「产品开发推进、完成可运行版本」。",
        TableClaim(
            row="9:30-12:00",
            col="Day 4",
            value="产品开发推进\n完成可运行版本",
        ),
        [_cell("产品开发推进\n完成可运行版本", row="9:30-12:00", col="Day 4")],
    )
    assert result["status"] == "supported"
