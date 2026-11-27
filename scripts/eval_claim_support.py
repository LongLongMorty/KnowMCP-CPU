#!/usr/bin/env python3
"""Evaluate the deterministic claim-support checker on a small labelled set.

    python scripts/eval_claim_support.py
    python scripts/eval_claim_support.py --json
    python scripts/eval_claim_support.py --sweep

The set lives in ``tests/fixtures/claim_support/cases.jsonl``.  It is
deliberately small and adversarial: exact/number/unit cases, missing subjects,
negation, direction conflicts, semantic paraphrases, unchecked cases and
multi-evidence selection.  Labels are semantic, so paraphrases are expected to
be false negatives for the lexical checker; contradiction cases must not be
reported as supported.
"""

from __future__ import annotations

import argparse
import json
import sys
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from knowmcp.claims import Claim, Evidence, assess_claims  # noqa: E402

DEFAULT_CASES = ROOT / "tests" / "fixtures" / "claim_support" / "cases.jsonl"
CATEGORIES = (
    "exact",
    "wrong_number",
    "wrong_unit",
    "missing_subject",
    "negation",
    "direction",
    "paraphrase",
    "unchecked",
    "multi_evidence",
)
CONTRADICTION_CATEGORIES = {
    "wrong_number",
    "wrong_unit",
    "missing_subject",
    "negation",
    "direction",
}
SWEEP = ((0.8, 0.5), (0.8, 0.6), (0.7, 0.5), (0.7, 0.6), (0.8, 0.4), (0.4, 0.3), (0.25, 0.15))


def load_cases(path: Path) -> list[dict]:
    cases: list[dict] = []
    for line_number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
        if not line.strip():
            continue
        case = json.loads(line)
        case["_line"] = line_number
        cases.append(case)
    return cases


def classify(result: dict, supported_threshold: float, partial_threshold: float) -> str:
    if result["status"] == "unchecked":
        return "unchecked"
    if result["missing_numbers"] or result["unit_mismatches"]:
        return "unsupported"
    coverage = float(result.get("coverage") or 0.0)
    if coverage < partial_threshold:
        return "unsupported"
    if (
        coverage < supported_threshold
        or result.get("negation_unverified")
        or result.get("direction_unverified")
    ):
        return "partial"
    return "supported"


def evaluate(
    cases: list[dict],
    *,
    supported_threshold: float = 0.8,
    partial_threshold: float = 0.5,
) -> dict:
    records: list[dict] = []
    for case in cases:
        evidence = {
            item["chunk_id"]: Evidence(
                chunk_id=item["chunk_id"],
                text=item["text"],
            )
            for item in case.get("evidence") or []
        }
        ids = case.get("citations")
        if ids is None:
            ids = list(evidence)
        claim = Claim(text=case["claim"], citations=tuple(ids))
        result = assess_claims([claim], evidence, ids)["claims"][0]
        records.append(
            {
                "id": case["id"],
                "category": case["category"],
                "gold": case["gold"],
                "prediction": classify(
                    result, supported_threshold, partial_threshold
                ),
                "coverage": result.get("coverage"),
                "reason": result.get("reason"),
            }
        )
    return summarize(records)


def summarize(records: list[dict]) -> dict:
    total = len(records)
    supported = [item for item in records if item["gold"] == "supported"]
    supported_hit = [item for item in supported if item["prediction"] == "supported"]
    contradictions = [
        item for item in records if item["category"] in CONTRADICTION_CATEGORIES
    ]
    rejected = [
        item for item in contradictions if item["prediction"] in {"partial", "unsupported"}
    ]
    false_positives = [
        item
        for item in records
        if item["gold"] != "supported" and item["prediction"] == "supported"
    ]
    false_negatives = [
        item
        for item in records
        if item["gold"] == "supported" and item["prediction"] != "supported"
    ]
    abstentions = [
        item
        for item in records
        if item["gold"] == "unsupported" and item["prediction"] == "unchecked"
    ]
    unchecked = [item for item in records if item["gold"] == "unchecked"]
    unchecked_hit = [item for item in unchecked if item["prediction"] == "unchecked"]

    per_category: dict[str, dict] = {}
    for category in CATEGORIES:
        items = [item for item in records if item["category"] == category]
        if not items:
            continue
        per_category[category] = {
            "total": len(items),
            "gold": dict(Counter(item["gold"] for item in items)),
            "predicted": dict(Counter(item["prediction"] for item in items)),
            "supported_hit": sum(
                1
                for item in items
                if item["gold"] == "supported" and item["prediction"] == "supported"
            ),
            "rejected": sum(
                1
                for item in items
                if item["category"] in CONTRADICTION_CATEGORIES
                and item["prediction"] in {"partial", "unsupported"}
            ),
        }

    return {
        "total": total,
        "supported_total": len(supported),
        "supported_hit": len(supported_hit),
        "supported_recall": round(len(supported_hit) / len(supported), 4) if supported else 0.0,
        "contradiction_total": len(contradictions),
        "contradiction_rejected": len(rejected),
        "contradiction_recall": round(len(rejected) / len(contradictions), 4)
        if contradictions
        else 0.0,
        "false_positives": false_positives,
        "false_negatives": false_negatives,
        "abstentions": abstentions,
        "unchecked_total": len(unchecked),
        "unchecked_hit": len(unchecked_hit),
        "per_category": per_category,
        "confusion": {
            gold: dict(Counter(item["prediction"] for item in records if item["gold"] == gold))
            for gold in ("supported", "unsupported", "unchecked")
        },
    }


def print_report(result: dict) -> None:
    print(f"cases: {result['total']}")
    print(
        f"supported recall: {result['supported_hit']}/{result['supported_total']} "
        f"({result['supported_recall']:.2f})"
    )
    print(
        f"contradiction rejection: {result['contradiction_rejected']}/"
        f"{result['contradiction_total']} ({result['contradiction_recall']:.2f})"
    )
    print(f"unchecked correct: {result['unchecked_hit']}/{result['unchecked_total']}")
    print(f"false positives: {len(result['false_positives'])}")
    for item in result["false_positives"]:
        print(f"  {item['id']}: {item['prediction']} (gold {item['gold']})")
    print(f"false negatives: {len(result['false_negatives'])}")
    for item in result["false_negatives"]:
        print(
            f"  {item['id']}: {item['prediction']} "
            f"(gold {item['gold']}, coverage {item['coverage']}, reason {item['reason']})"
        )
    print(f"abstentions: {len(result['abstentions'])}")
    print("by category:")
    for category, stats in result["per_category"].items():
        print(
            f"  {category:16} total={stats['total']:2} "
            f"gold={stats['gold']} predicted={stats['predicted']}"
        )


def print_sweep(cases: list[dict]) -> None:
    print("threshold sweep (supported, partial) -> FP / FN / contradiction / supported recall")
    for supported_threshold, partial_threshold in SWEEP:
        result = evaluate(
            cases,
            supported_threshold=supported_threshold,
            partial_threshold=partial_threshold,
        )
        print(
            f"  ({supported_threshold:.2f}, {partial_threshold:.2f}) -> "
            f"FP={len(result['false_positives'])} "
            f"FN={len(result['false_negatives'])} "
            f"contradiction={result['contradiction_rejected']}/{result['contradiction_total']} "
            f"recall={result['supported_recall']:.2f}"
        )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--cases", type=Path, default=DEFAULT_CASES)
    parser.add_argument("--json", action="store_true", dest="as_json")
    parser.add_argument("--sweep", action="store_true")
    args = parser.parse_args(argv)

    if not args.cases.is_file():
        print(f"ERROR: cases file not found: {args.cases}", file=sys.stderr)
        return 1
    cases = load_cases(args.cases)
    result = evaluate(cases)
    if args.as_json:
        print(json.dumps(result, ensure_ascii=False, indent=2))
    else:
        print_report(result)
    if args.sweep:
        print_sweep(cases)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
