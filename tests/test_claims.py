from __future__ import annotations

from decimal import Decimal

from knowmcp.claims import (
    Claim,
    Evidence,
    assess_claims,
    claim_terms,
    extract_number_units,
    extract_numbers,
    has_negation,
    score_claim,
    split_claims,
)


def _evidence(text: str, chunk_id: str = "c1") -> Evidence:
    return Evidence(chunk_id=chunk_id, text=text)


def test_split_claims_keeps_offsets_and_sentences() -> None:
    answer = (
        "2025年营收为12.3亿元。净利润为2.1亿元，同比增长15%。\n"
        "- 经营现金流为正。"
    )
    claims, truncated = split_claims(answer)
    assert not truncated
    assert [claim.text for claim in claims] == [
        "2025年营收为12.3亿元。",
        "净利润为2.1亿元，同比增长15%。",
        "经营现金流为正。",
    ]
    for claim in claims:
        assert claim.start is not None and claim.end is not None
        assert answer[claim.start : claim.end] == claim.text


def test_split_claims_drops_short_fragments_but_keeps_numbers() -> None:
    claims, _ = split_claims("Intro line\n- a\n- item two")
    assert [claim.text for claim in claims] == ["Intro line", "item two"]

    numeric, _ = split_claims("42")
    assert [claim.text for claim in numeric] == ["42"]


def test_split_claims_hard_cuts_long_text_and_truncates() -> None:
    claims, truncated = split_claims("x" * 450)
    assert not truncated
    assert [len(claim.text) for claim in claims] == [400, 50]

    answer = "".join(f"claim {index}。" for index in range(50))
    limited, cut = split_claims(answer, max_claims=5)
    assert cut is True
    assert len(limited) == 5


def test_extract_numbers_and_units() -> None:
    assert extract_numbers("12,851,007.45 元") == {Decimal("12851007.45")}
    assert extract_numbers("-12.3 万元") == {Decimal("-12.3")}
    units = extract_number_units("12,851,007.45 万元")
    assert units[Decimal("12851007.45")] == {("CNY", Decimal(10_000))}
    assert has_negation("公司未计提坏账准备")
    assert has_negation("This is not supported")
    assert not has_negation("公司已计提坏账准备")


def test_score_supported_claim_and_quote_invariant() -> None:
    text = "Hello world. The answer is 42."
    result = score_claim("The answer is 42.", [_evidence(text)])
    assert result["status"] == "supported"
    assert result["numbers_ok"] is True
    assert result["coverage"] == 1.0
    evidence = result["evidence"][0]
    assert evidence["quote"] == text
    start, end = evidence["quote_span"]
    assert text[start:end] == evidence["quote"]


def test_score_missing_number_is_unsupported() -> None:
    result = score_claim(
        "The answer is 43.", [_evidence("Hello world. The answer is 42.")]
    )
    assert result["status"] == "unsupported"
    assert result["numbers_ok"] is False
    assert result["missing_numbers"] == ["43"]
    assert result["reason"] == "missing_numbers"


def test_score_chinese_claim_supported() -> None:
    text = "本期计提坏账准备 12,851,007.45 元。应收账款余额为 168,038,519.79 元。"
    result = score_claim("本期计提坏账准备 12,851,007.45 元。", [_evidence(text)])
    assert result["status"] == "supported"
    assert result["coverage"] == 1.0


def test_score_unit_mismatch_is_unsupported() -> None:
    text = "本期计提坏账准备 12,851,007.45 元。"
    result = score_claim("本期计提坏账准备 12,851,007.45 万元。", [_evidence(text)])
    assert result["status"] == "unsupported"
    assert result["reason"] == "unit_mismatch"
    assert result["unit_mismatches"][0]["number"] == "12851007.45"


def test_score_percent_unit_mismatch_is_unsupported() -> None:
    result = score_claim("同比增长 15%。", [_evidence("同比增长 15‰。")])
    assert result["status"] == "unsupported"
    assert result["reason"] == "unit_mismatch"


def test_score_low_coverage_is_unsupported() -> None:
    result = score_claim(
        "公司经营稳定。",
        [_evidence("本期计提坏账准备 12,851,007.45 元。")],
    )
    assert result["status"] == "unsupported"
    assert result["reason"] == "low_coverage"
    assert result["coverage"] == 0.0


def test_score_negation_mismatch_is_partial() -> None:
    result = score_claim(
        "公司未计提坏账准备。",
        [_evidence("本期计提坏账准备 12,851,007.45 元。")],
    )
    assert result["status"] == "partial"
    assert result["negation_unverified"] is True
    assert result["reason"] == "negation_unverified"


def test_score_numeric_only_claim() -> None:
    result = score_claim("42", [_evidence("The answer is 42.")])
    assert result["status"] == "supported"
    assert result["coverage"] == 1.0


def test_score_without_evidence_is_unchecked() -> None:
    result = score_claim("The answer is 42.", [])
    assert result["status"] == "unchecked"
    assert result["reason"] == "no_valid_citation"


def test_assess_claims_uses_per_claim_citations() -> None:
    claims = [
        Claim("Alpha is 42.", citations=("c1",)),
        Claim("Beta is 99.", citations=("c2",)),
    ]
    evidence = {
        "c1": Evidence("c1", "Alpha is 42."),
        "c2": Evidence("c2", "Beta is 99."),
    }
    result = assess_claims(claims, evidence)
    assert [claim["status"] for claim in result["claims"]] == [
        "supported",
        "supported",
    ]
    assert result["support"]["status"] == "supported"
    assert result["support"]["supported"] == 2


def test_assess_claims_falls_back_to_default_citations() -> None:
    result = assess_claims(
        [Claim("Alpha is 42.")],
        {"c1": Evidence("c1", "Alpha is 42.")},
        ["c1"],
    )
    assert result["claims"][0]["status"] == "supported"


def test_assess_claims_reports_partial_and_unsupported() -> None:
    claims = [
        Claim("Alpha is 42."),
        Claim("Gamma is 7."),
        Claim("Delta is 8."),
    ]
    evidence = {
        "c1": Evidence("c1", "Alpha is 42. Delta is 9."),
    }
    result = assess_claims(claims, evidence, ["c1"])
    assert [claim["status"] for claim in result["claims"]] == [
        "supported",
        "unsupported",
        "unsupported",
    ]
    assert result["support"]["status"] == "unsupported"
    assert result["support"]["unsupported"] == 2
    assert "not supported" in result["support"]["warning"]


def test_claim_terms_excludes_pure_numbers() -> None:
    terms = claim_terms("2025年营收为12.3亿元")
    assert "2025" not in terms
    assert "12" not in terms
    assert "营收" in terms


def test_number_bearing_candidate_is_not_ranked_out() -> None:
    evidence = {
        f"c{index}": Evidence(f"c{index}", "Alpha is 0.") for index in range(5)
    }
    evidence["c6"] = Evidence("c6", "The value is 42.")
    result = assess_claims(
        [Claim("Alpha is 42.")], evidence, list(evidence)
    )
    claim = result["claims"][0]
    assert claim["evidence"][0]["chunk_id"] == "c6"
    assert claim["status"] == "partial"
    assert claim["coverage"] == 0.5


def test_wrong_number_candidate_does_not_inflate_coverage() -> None:
    result = score_claim(
        "Alpha is 42.",
        [
            Evidence("c1", "Alpha is 0."),
            Evidence("c2", "The value is 42."),
        ],
    )
    assert result["status"] == "partial"
    assert result["coverage"] == 0.5
    assert result["evidence"][0]["chunk_id"] == "c2"


def test_truncated_support_is_partial() -> None:
    result = assess_claims(
        [Claim("Alpha is 42.")],
        {"c1": Evidence("c1", "Alpha is 42.")},
        ["c1"],
        truncated=True,
    )
    assert result["support"]["status"] == "partial"
    assert "truncated" in result["support"]["warning"]


def test_direction_conflict_is_partial() -> None:
    result = score_claim(
        "经营活动现金净流入 100 万元。",
        [Evidence("c1", "经营活动现金净流出 100 万元。")],
    )
    assert result["status"] == "partial"
    assert result["direction_unverified"] is True
    assert result["reason"] == "direction_unverified"


def test_direction_consistent_is_supported() -> None:
    result = score_claim(
        "净利润同比增长 15%。",
        [Evidence("c1", "净利润同比增长 15%。")],
    )
    assert result["status"] == "supported"
    assert result["direction_unverified"] is False


def test_direction_contrast_in_evidence_is_not_flagged() -> None:
    result = score_claim(
        "营业收入增长 15%。",
        [Evidence("c1", "营业收入增长 15%，净利润下降 2%。")],
    )
    assert result["direction_unverified"] is False
