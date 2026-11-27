#!/usr/bin/env python3
"""Evaluate a semantic LLM judge on the labelled claim-support cases.

The lexical checker is deterministic and cheap but misses paraphrases.  This
script asks a reader model to judge whether each claim is semantically supported
by its cited evidence, then compares the verdicts with the same human labels
used by ``eval_claim_support.py``.

The judge is an evaluation tool, not a production dependency: it is run
offline, one call per claim, and its verdicts are stored under data/eval/.

    python scripts/eval_claim_judge.py --limit 2      # smoke
    python scripts/eval_claim_judge.py                # all cases
    python scripts/eval_claim_judge.py --json

Existing result IDs are skipped, so an interrupted run can resume.
"""

from __future__ import annotations

import argparse
import json
import statistics
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "scripts"))

from eval_claim_support import DEFAULT_CASES, evaluate, load_cases  # noqa: E402
from eval_table_quality_reader import cli_dir, run_reader  # noqa: E402

DEFAULT_MODEL = "opencode-go/deepseek-v4.1-flash"
DEFAULT_OUT = ROOT / "data" / "eval" / "claim_judge"

PROMPT = """You are a careful claim-support judge. Use only the evidence below.

Decide whether the claim is semantically supported by the evidence.
Rules:
- A paraphrase is supported when the evidence entails the same meaning.
- A contradiction, wrong number, wrong unit, wrong subject/entity, or missing
  evidence is unsupported.
- Do not use outside knowledge. Do not call tools.

Claim:
{claim}

Evidence:
{evidence}

Return ONLY valid JSON with this shape:
{{"verdict":"supported","reason":"<short>"}}
The verdict must be exactly "supported" or "unsupported"."""


def evidence_text(case: dict) -> str:
    ids = case.get("citations")
    if ids is None:
        ids = [item["chunk_id"] for item in case.get("evidence") or []]
    items = {item["chunk_id"]: item["text"] for item in case.get("evidence") or []}
    parts = [
        f"[{chunk_id}]\n{items[chunk_id]}"
        for chunk_id in ids
        if chunk_id in items
    ]
    return "\n\n".join(parts) if parts else "(no cited evidence)"


def parse_verdict(text: str) -> tuple[str, str]:
    start = text.find("{")
    end = text.rfind("}")
    if start >= 0 and end > start:
        try:
            payload = json.loads(text[start : end + 1])
        except json.JSONDecodeError:
            payload = None
        if isinstance(payload, dict):
            verdict = str(payload.get("verdict") or "").strip().lower()
            if verdict in {"supported", "unsupported"}:
                return verdict, str(payload.get("reason") or "")
    lowered = text.strip().lower()
    if "unsupported" in lowered or "insufficient" in lowered:
        return "unsupported", text.strip()[:200]
    if "supported" in lowered:
        return "supported", text.strip()[:200]
    return "unparsed", text.strip()[:200]


def load_results(path: Path) -> dict[str, dict]:
    results: dict[str, dict] = {}
    if not path.exists():
        return results
    for line in path.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        item = json.loads(line)
        results[item["id"]] = item
    return results


def run_judge(
    cases: list[dict],
    out_dir: Path,
    *,
    model: str,
    limit: int | None,
    sleep_seconds: float,
) -> Path:
    out_dir.mkdir(parents=True, exist_ok=True)
    results_path = out_dir / "results.jsonl"
    done = load_results(results_path)
    workdir = cli_dir(out_dir)
    selected = [case for case in cases if case["id"] not in done]
    if limit:
        selected = selected[:limit]

    with results_path.open("a", encoding="utf-8") as handle:
        for index, case in enumerate(selected, 1):
            prompt = PROMPT.format(
                claim=case["claim"],
                evidence=evidence_text(case),
            )
            print(
                f"[{index}/{len(selected)}] {case['id']} ({case['category']})",
                file=sys.stderr,
            )
            started = time.monotonic()
            error = None
            raw = ""
            try:
                raw = run_reader(prompt, workdir, model)
                verdict, reason = parse_verdict(raw)
            except Exception as exc:  # noqa: BLE001
                error = str(exc)
                verdict, reason = "error", ""
            elapsed = round(time.monotonic() - started, 2)
            record = {
                "id": case["id"],
                "category": case["category"],
                "gold": case["gold"],
                "claim": case["claim"],
                "model": model,
                "verdict": verdict,
                "reason": reason,
                "elapsed_seconds": elapsed,
                "error": error,
                "raw": raw[:4000],
            }
            handle.write(json.dumps(record, ensure_ascii=False) + "\n")
            handle.flush()
            print(f"    -> {verdict} ({elapsed:.1f}s)", file=sys.stderr)
            if sleep_seconds:
                time.sleep(sleep_seconds)
    return results_path


def summarize(cases: list[dict], results: dict[str, dict], model: str) -> dict:
    records = []
    for case in cases:
        result = results.get(case["id"])
        if result is None:
            continue
        records.append(
            {
                "id": case["id"],
                "category": case["category"],
                "gold": case["gold"],
                "verdict": result["verdict"],
                "reason": result.get("reason", ""),
                "elapsed_seconds": result.get("elapsed_seconds"),
                "error": result.get("error"),
            }
        )

    supported = [item for item in records if item["gold"] == "supported"]
    supported_hit = [item for item in supported if item["verdict"] == "supported"]
    contradictions = [
        item for item in records if item["category"] in {
            "wrong_number",
            "wrong_unit",
            "missing_subject",
            "negation",
            "direction",
        }
    ]
    rejected = [
        item for item in contradictions if item["verdict"] == "unsupported"
    ]
    false_positives = [
        item
        for item in records
        if item["gold"] != "supported" and item["verdict"] == "supported"
    ]
    false_negatives = [
        item
        for item in records
        if item["gold"] == "supported" and item["verdict"] != "supported"
    ]
    unchecked = [item for item in records if item["gold"] == "unchecked"]
    unchecked_hit = [item for item in unchecked if item["verdict"] == "unsupported"]
    errors = [item for item in records if item["verdict"] == "error"]
    latencies = [
        item["elapsed_seconds"]
        for item in records
        if isinstance(item.get("elapsed_seconds"), (int, float))
    ]

    by_category: dict[str, dict] = {}
    for category in sorted({item["category"] for item in records}):
        items = [item for item in records if item["category"] == category]
        by_category[category] = {
            "total": len(items),
            "supported": sum(1 for item in items if item["verdict"] == "supported"),
            "unsupported": sum(1 for item in items if item["verdict"] == "unsupported"),
            "error": sum(1 for item in items if item["verdict"] == "error"),
        }

    return {
        "model": model,
        "total": len(records),
        "supported_total": len(supported),
        "supported_hit": len(supported_hit),
        "supported_recall": round(len(supported_hit) / len(supported), 4)
        if supported
        else 0.0,
        "contradiction_total": len(contradictions),
        "contradiction_rejected": len(rejected),
        "contradiction_recall": round(len(rejected) / len(contradictions), 4)
        if contradictions
        else 0.0,
        "false_positives": false_positives,
        "false_negatives": false_negatives,
        "unchecked_total": len(unchecked),
        "unchecked_as_unsupported": len(unchecked_hit),
        "errors": len(errors),
        "latency_seconds": {
            "mean": round(statistics.mean(latencies), 2) if latencies else None,
            "p50": round(statistics.median(latencies), 2) if latencies else None,
            "max": round(max(latencies), 2) if latencies else None,
        },
        "by_category": by_category,
        "records": records,
    }


def print_report(summary: dict, lexical: dict) -> None:
    print(f"model: {summary['model']}")
    print(f"cases: {summary['total']}")
    print(
        f"supported recall: {summary['supported_hit']}/{summary['supported_total']} "
        f"({summary['supported_recall']:.2f})"
    )
    print(
        f"contradiction rejection: {summary['contradiction_rejected']}/"
        f"{summary['contradiction_total']} ({summary['contradiction_recall']:.2f})"
    )
    print(
        f"unchecked treated as unsupported: "
        f"{summary['unchecked_as_unsupported']}/{summary['unchecked_total']}"
    )
    print(f"false positives: {len(summary['false_positives'])}")
    for item in summary["false_positives"]:
        print(f"  {item['id']}: {item['reason']}")
    print(f"false negatives: {len(summary['false_negatives'])}")
    for item in summary["false_negatives"]:
        print(f"  {item['id']}: {item['reason']}")
    print(f"errors: {summary['errors']}")
    print(
        f"latency: mean={summary['latency_seconds']['mean']}s "
        f"p50={summary['latency_seconds']['p50']}s "
        f"max={summary['latency_seconds']['max']}s"
    )
    print("by category:")
    for category, stats in summary["by_category"].items():
        print(f"  {category:16} {stats}")
    print(
        "lexical baseline: "
        f"supported {lexical['supported_hit']}/{lexical['supported_total']}, "
        f"contradiction {lexical['contradiction_rejected']}/{lexical['contradiction_total']}, "
        f"FP {len(lexical['false_positives'])}, "
        f"FN {len(lexical['false_negatives'])}"
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--cases", type=Path, default=DEFAULT_CASES)
    parser.add_argument("--out", type=Path, default=DEFAULT_OUT)
    parser.add_argument("--model", default=DEFAULT_MODEL)
    parser.add_argument("--limit", type=int, default=None)
    parser.add_argument("--sleep", type=float, default=0.0)
    parser.add_argument("--json", action="store_true", dest="as_json")
    args = parser.parse_args(argv)

    if not args.cases.is_file():
        print(f"ERROR: cases file not found: {args.cases}", file=sys.stderr)
        return 1
    cases = load_cases(args.cases)
    results_path = run_judge(
        cases,
        args.out,
        model=args.model,
        limit=args.limit,
        sleep_seconds=args.sleep,
    )
    results = load_results(results_path)
    summary = summarize(cases, results, args.model)
    lexical = evaluate(cases)
    if args.as_json:
        print(json.dumps({"judge": summary, "lexical": lexical}, ensure_ascii=False, indent=2))
    else:
        print_report(summary, lexical)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
