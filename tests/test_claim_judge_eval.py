from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

from eval_claim_judge import parse_verdict, summarize  # noqa: E402


def test_parse_verdict_accepts_json() -> None:
    verdict, reason = parse_verdict(
        '```json\n{"verdict":"supported","reason":"paraphrase"}\n```'
    )
    assert verdict == "supported"
    assert reason == "paraphrase"


def test_parse_verdict_falls_back_to_text() -> None:
    assert parse_verdict("This is unsupported by the evidence.")[0] == "unsupported"
    assert parse_verdict("This is supported by the evidence.")[0] == "supported"
    assert parse_verdict("I cannot tell.")[0] == "unparsed"


def test_summarize_counts_false_positives_and_negatives() -> None:
    cases = [
        {"id": "a", "category": "exact", "gold": "supported"},
        {"id": "b", "category": "paraphrase", "gold": "supported"},
        {"id": "c", "category": "wrong_number", "gold": "unsupported"},
        {"id": "d", "category": "unchecked", "gold": "unchecked"},
    ]
    results = {
        "a": {"verdict": "supported", "reason": "", "elapsed_seconds": 1.0},
        "b": {"verdict": "unsupported", "reason": "", "elapsed_seconds": 2.0},
        "c": {"verdict": "supported", "reason": "", "elapsed_seconds": 3.0},
        "d": {"verdict": "unsupported", "reason": "", "elapsed_seconds": 4.0},
    }
    summary = summarize(cases, results, "test-model")
    assert summary["supported_total"] == 2
    assert summary["supported_hit"] == 1
    assert summary["contradiction_rejected"] == 0
    assert [item["id"] for item in summary["false_positives"]] == ["c"]
    assert [item["id"] for item in summary["false_negatives"]] == ["b"]
    assert summary["unchecked_as_unsupported"] == 1
    assert summary["latency_seconds"]["mean"] == 2.5
