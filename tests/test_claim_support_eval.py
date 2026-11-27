from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts" / "eval_claim_support.py"
CASES = ROOT / "tests" / "fixtures" / "claim_support" / "cases.jsonl"

CATEGORIES = {
    "exact",
    "wrong_number",
    "wrong_unit",
    "missing_subject",
    "negation",
    "direction",
    "paraphrase",
    "unchecked",
    "multi_evidence",
}
GOLD = {"supported", "unsupported", "unchecked"}


def _cases() -> list[dict]:
    return [
        json.loads(line)
        for line in CASES.read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]


def _run(*args: str) -> subprocess.CompletedProcess[str]:
    env = dict(os.environ)
    env["PYTHONIOENCODING"] = "utf-8"
    return subprocess.run(
        [sys.executable, str(SCRIPT), *args],
        cwd=ROOT,
        capture_output=True,
        text=True,
        encoding="utf-8",
        env=env,
    )


def test_cases_schema() -> None:
    cases = _cases()
    assert len(cases) >= 30
    ids = [case["id"] for case in cases]
    assert len(ids) == len(set(ids))
    for case in cases:
        assert case["category"] in CATEGORIES, case["id"]
        assert case["gold"] in GOLD, case["id"]
        assert case["claim"], case["id"]
        chunk_ids = [item["chunk_id"] for item in case.get("evidence") or []]
        assert len(chunk_ids) == len(set(chunk_ids)), case["id"]
        for citation in case.get("citations") or []:
            assert citation in chunk_ids, case["id"]


def test_baseline_has_no_false_positives() -> None:
    result = _run("--json")
    assert result.returncode == 0, result.stderr
    data = json.loads(result.stdout)
    assert data["false_positives"] == []
    assert data["contradiction_total"] == 20
    assert data["contradiction_rejected"] == 20
    assert data["unchecked_hit"] == data["unchecked_total"] == 3
    assert data["supported_hit"] == 9
    assert data["supported_total"] == 13


def test_known_paraphrase_false_negatives() -> None:
    result = _run("--json")
    data = json.loads(result.stdout)
    false_negatives = {item["id"] for item in data["false_negatives"]}
    assert false_negatives == {
        "para-en-sales",
        "para-zh-profit",
        "para-zh-revenue",
        "para-en-topline",
    }
    assert all(
        item["category"] == "paraphrase" for item in data["false_negatives"]
    )


def test_contradiction_categories_are_rejected() -> None:
    result = _run("--json")
    data = json.loads(result.stdout)
    exact = data["per_category"]["exact"]
    assert exact["supported_hit"] == exact["total"]
    for category in (
        "wrong_number",
        "wrong_unit",
        "missing_subject",
        "negation",
        "direction",
    ):
        stats = data["per_category"][category]
        assert stats["rejected"] == stats["total"], category


def test_missing_cases_file_fails() -> None:
    result = _run("--cases", str(ROOT / "tests" / "fixtures" / "missing.jsonl"))
    assert result.returncode == 1
    assert "not found" in result.stderr
