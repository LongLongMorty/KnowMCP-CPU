from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

from eval_real_claim_support import load_cases, parse_answer, summarize  # noqa: E402

CASES = ROOT / "tests" / "fixtures" / "claim_support" / "real_cases.jsonl"


def test_cases_schema_and_selection() -> None:
    cases = load_cases(CASES)
    assert len(cases) == 31
    assert len({case["id"] for case in cases}) == len(cases)
    assert sum(case["kind"] == "real" for case in cases) == 21
    assert sum(case["kind"] == "synthetic" for case in cases) == 10
    for case in cases:
        assert case["question"]
        assert case["raw_text"]
        assert isinstance(case["grid"], dict)


def test_parse_answer_accepts_json_and_falls_back() -> None:
    parsed = parse_answer(
        '```json\n{"value":"42","answer":"The answer is 42.","citation":"42"}\n```'
    )
    assert parsed == {
        "value": "42",
        "answer": "The answer is 42.",
        "citation": "42",
    }
    assert parse_answer("42")["value"] == "42"


def test_summarize_excludes_errors_and_marks_cases() -> None:
    cases = [
        {"id": "a", "kind": "real", "table": "t", "gold": "42", "raw_text": "The answer is 42."},
        {"id": "b", "kind": "real", "table": "t", "gold": "42", "raw_text": "The answer is 42. Wrong 99."},
        {"id": "c", "kind": "real", "table": "t", "gold": "42", "raw_text": "No number here."},
        {"id": "d", "kind": "real", "table": "t", "gold": "42", "raw_text": "The answer is 42."},
    ]
    results = {
        "a": {"value": "42", "answer": "42", "correct": True, "citation_ok": True, "elapsed_seconds": 1.0},
        "b": {"value": "99", "answer": "99", "correct": False, "citation_ok": True, "elapsed_seconds": 2.0},
        "c": {"value": "42", "answer": "42", "correct": True, "citation_ok": False, "elapsed_seconds": 3.0},
        "d": {"value": "", "answer": "", "correct": False, "citation_ok": False, "elapsed_seconds": 4.0, "error": "timeout"},
    }
    summary = summarize(cases, results, "test-model")
    assert summary["total"] == 4
    assert summary["answered"] == 3
    assert summary["errors"] == 1
    assert summary["correct"] == 2
    assert summary["wrong"] == 1
    assert summary["correct_supported"] == 1
    assert summary["wrong_supported"] == 1
    assert summary["wrong_rejected"] == 0
    assert [item["id"] for item in summary["correct_but_unsupported"]] == ["c"]
    assert [item["id"] for item in summary["wrong_but_supported"]] == ["b"]
    assert summary["citation_ok"] == 2
    assert summary["latency_seconds"]["mean"] == 2.0
