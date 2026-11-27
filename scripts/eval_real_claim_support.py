#!/usr/bin/env python3
"""Real-answer claim-support evaluation on table questions.

The complex-PDF reader artifacts are not in the repository.  This evaluation
uses the existing table benchmark instead: real table questions (21) plus
adversarial tables (10), the raw OCR text and grid, and a freshly generated
reader answer with a citation.  Correctness is measured against the gold cell
value; claim support is measured against the raw OCR text only (the independent
source), so a reader that copies a misaligned grid value can be caught.

    python scripts/eval_real_claim_support.py --limit 2   # smoke
    python scripts/eval_real_claim_support.py             # all 31 cases
    python scripts/eval_real_claim_support.py --json

Results are kept under data/eval/real_claim_support/ (gitignored); existing ids
are skipped so the run can resume.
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

from eval_table_quality_reader import cli_dir, matches, norm, run_reader  # noqa: E402

from knowmcp.claims import Claim, Evidence, assess_claims  # noqa: E402

DEFAULT_CASES = ROOT / "tests" / "fixtures" / "claim_support" / "real_cases.jsonl"
DEFAULT_OUT = ROOT / "data" / "eval" / "real_claim_support"
DEFAULT_MODEL = "opencode-go/deepseek-v4.1-flash"

PROMPT = """You are a careful table reader. Use only the evidence below.

Question:
{question}

Raw OCR text:
{raw_text}

Table grid (may be misaligned; the raw OCR text is the independent source):
{grid}

Answer in one complete sentence. Include the row and column labels and the value.
If the evidence is insufficient, say so. Do not use outside knowledge.

Return ONLY valid JSON with this shape:
{{"value":"<cell value>","answer":"<one complete sentence>","citation":"<exact quote from raw OCR text>"}}"""


def load_cases(path: Path) -> list[dict]:
    return [
        json.loads(line)
        for line in path.read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]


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


def parse_answer(text: str) -> dict:
    start = text.find("{")
    end = text.rfind("}")
    if start >= 0 and end > start:
        try:
            payload = json.loads(text[start : end + 1])
        except json.JSONDecodeError:
            payload = None
        if isinstance(payload, dict):
            return {
                "value": str(payload.get("value") or "").strip(),
                "answer": str(payload.get("answer") or "").strip(),
                "citation": str(payload.get("citation") or "").strip(),
            }
    return {"value": text.strip(), "answer": text.strip(), "citation": ""}


def run_probe(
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
                question=case["question"],
                raw_text=case["raw_text"],
                grid=json.dumps(case["grid"], ensure_ascii=False),
            )
            print(
                f"[{index}/{len(selected)}] {case['id']} ({case['kind']})",
                file=sys.stderr,
            )
            started = time.monotonic()
            error = None
            raw = ""
            try:
                raw = run_reader(prompt, workdir, model)
                parsed = parse_answer(raw)
            except Exception as exc:  # noqa: BLE001
                error = str(exc)
                parsed = {"value": "", "answer": "", "citation": ""}
            elapsed = round(time.monotonic() - started, 2)
            record = {
                "id": case["id"],
                "kind": case["kind"],
                "table": case["table"],
                "gold": case["gold"],
                "question": case["question"],
                "value": parsed["value"],
                "answer": parsed["answer"],
                "citation": parsed["citation"],
                "correct": matches(parsed["value"], case["gold"]),
                "citation_ok": bool(
                    parsed["citation"]
                    and norm(parsed["citation"]) in norm(case["raw_text"])
                ),
                "model": model,
                "elapsed_seconds": elapsed,
                "error": error,
                "raw": raw[:4000],
            }
            handle.write(json.dumps(record, ensure_ascii=False) + "\n")
            handle.flush()
            print(
                f"    -> correct={record['correct']} value={record['value'][:40]!r} "
                f"citation_ok={record['citation_ok']} ({elapsed:.1f}s)",
                file=sys.stderr,
            )
            if sleep_seconds:
                time.sleep(sleep_seconds)
    return results_path


def summarize(cases: list[dict], results: dict[str, dict], model: str) -> dict:
    records: list[dict] = []
    for case in cases:
        result = results.get(case["id"])
        if result is None:
            continue
        claim_text = result["value"] or result["answer"]
        support = assess_claims(
            [Claim(claim_text, citations=("raw",))],
            {"raw": Evidence("raw", case["raw_text"])},
            ["raw"],
        )["claims"][0]
        records.append(
            {
                "id": case["id"],
                "kind": case["kind"],
                "table": case["table"],
                "gold": case["gold"],
                "value": result["value"],
                "answer": claim_text,
                "correct": bool(result["correct"]),
                "citation_ok": bool(result["citation_ok"]),
                "support": support["status"],
                "support_reason": support["reason"],
                "support_coverage": support["coverage"],
                "elapsed_seconds": result.get("elapsed_seconds"),
                "error": result.get("error"),
            }
        )

    errors = [item for item in records if item["error"]]
    answered = [item for item in records if not item["error"]]
    correct = [item for item in answered if item["correct"]]
    wrong = [item for item in answered if not item["correct"]]
    correct_supported = [item for item in correct if item["support"] == "supported"]
    wrong_supported = [item for item in wrong if item["support"] == "supported"]
    wrong_rejected = [
        item for item in wrong if item["support"] in {"partial", "unsupported"}
    ]
    correct_unsupported = [
        item for item in correct if item["support"] != "supported"
    ]
    citation_ok = [item for item in answered if item["citation_ok"]]
    latencies = [
        item["elapsed_seconds"]
        for item in answered
        if isinstance(item.get("elapsed_seconds"), (int, float))
    ]

    def stats(items: list[dict]) -> dict:
        return {
            "total": len(items),
            "correct": sum(1 for item in items if item["correct"]),
            "supported": sum(1 for item in items if item["support"] == "supported"),
            "partial": sum(1 for item in items if item["support"] == "partial"),
            "unsupported": sum(1 for item in items if item["support"] == "unsupported"),
            "unchecked": sum(1 for item in items if item["support"] == "unchecked"),
        }

    return {
        "model": model,
        "total": len(records),
        "answered": len(answered),
        "errors": len(errors),
        "correct": len(correct),
        "wrong": len(wrong),
        "correct_supported": len(correct_supported),
        "correct_recall": round(len(correct_supported) / len(correct), 4)
        if correct
        else 0.0,
        "wrong_supported": len(wrong_supported),
        "wrong_rejected": len(wrong_rejected),
        "wrong_rejection_rate": round(len(wrong_rejected) / len(wrong), 4)
        if wrong
        else 0.0,
        "correct_but_unsupported": correct_unsupported,
        "wrong_but_supported": wrong_supported,
        "citation_ok": len(citation_ok),
        "citation_rate": round(len(citation_ok) / len(answered), 4)
        if answered
        else 0.0,
        "latency_seconds": {
            "mean": round(statistics.mean(latencies), 2) if latencies else None,
            "p50": round(statistics.median(latencies), 2) if latencies else None,
            "max": round(max(latencies), 2) if latencies else None,
        },
        "by_kind": {
            kind: stats([item for item in records if item["kind"] == kind])
            for kind in ("real", "synthetic")
            if any(item["kind"] == kind for item in records)
        },
        "records": records,
    }


def print_report(summary: dict) -> None:
    print(f"model: {summary['model']}")
    print(
        f"cases: {summary['total']} answered: {summary['answered']} "
        f"errors: {summary['errors']} "
        f"(correct {summary['correct']}, wrong {summary['wrong']})"
    )
    print(
        f"correct answers supported: {summary['correct_supported']}/"
        f"{summary['correct']} ({summary['correct_recall']:.2f})"
    )
    print(
        f"wrong answers rejected: {summary['wrong_rejected']}/"
        f"{summary['wrong']} ({summary['wrong_rejection_rate']:.2f})"
    )
    print(f"citation valid: {summary['citation_ok']}/{summary['answered']} "
          f"({summary['citation_rate']:.2f})")
    print(f"wrong but supported: {len(summary['wrong_but_supported'])}")
    for item in summary["wrong_but_supported"]:
        print(
            f"  {item['id']}: value={item['value']!r} gold={item['gold']!r} "
            f"coverage={item['support_coverage']} reason={item['support_reason']}"
        )
    print(
        f"correct but unsupported by cited raw text: "
        f"{len(summary['correct_but_unsupported'])}"
    )
    for item in summary["correct_but_unsupported"]:
        print(
            f"  {item['id']}: value={item['value']!r} support={item['support']} "
            f"reason={item['support_reason']} coverage={item['support_coverage']}"
        )
    print(
        f"latency: mean={summary['latency_seconds']['mean']}s "
        f"p50={summary['latency_seconds']['p50']}s "
        f"max={summary['latency_seconds']['max']}s"
    )
    print("by kind:")
    for kind, stats in summary["by_kind"].items():
        print(f"  {kind}: {stats}")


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
    results_path = run_probe(
        cases,
        args.out,
        model=args.model,
        limit=args.limit,
        sleep_seconds=args.sleep,
    )
    summary = summarize(cases, load_results(results_path), args.model)
    if args.as_json:
        print(json.dumps(summary, ensure_ascii=False, indent=2))
    else:
        print_report(summary)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
