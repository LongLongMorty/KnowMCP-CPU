#!/usr/bin/env python3
"""Replay real table answers through table-aware claim verification.

The reader results in ``data/eval/real_claim_support/results.jsonl`` were
produced before table claims existed.  This script takes those answers and
replays the 25 cases whose question names a row and a column:

* ``exact``  - the hand-verified gold grid cell at the case coordinates.  This
  measures value comparison only: does the verifier reject a wrong value when
  the intended cell is known?
* ``lookup`` - all gold cells whose row/column labels match the question, using
  the same normalized substring semantics as ``lookup_facts``.  This measures
  what an agent gets when it passes the labels from the question, including
  merged headers that make a label ambiguous.
* ``corrupted`` - synthetic tables only.  The fixture grid is silently
  corrupted (shifted/swapped quarters), while the raw OCR text is correct.
  This is a boundary check: when facts are wrong, correct answers are rejected.

Cases whose question does not match the 行/列 template (011/084) are reported
as skipped; they cannot be expressed under the current table-claim contract
(011 is a key-value card; 084 has no structured gold grid).

Usage::

    python scripts/eval_table_claim_support.py --limit 5   # smoke
    python scripts/eval_table_claim_support.py             # all arms
    python scripts/eval_table_claim_support.py --json

The reader results are a local, gitignored artifact; see
``docs/reppit/table-aware-claim/evaluation.md`` for the recorded run.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
import unicodedata
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from knowmcp.table_claims import (  # noqa: E402
    TableCell,
    TableClaim,
    assess_table_claim,
)
from knowmcp.table_quality import quality_from_grid  # noqa: E402

DEFAULT_CASES = ROOT / "tests" / "fixtures" / "claim_support" / "real_cases.jsonl"
DEFAULT_RESULTS = ROOT / "data" / "eval" / "real_claim_support" / "results.jsonl"
DEFAULT_OUT = ROOT / "data" / "eval" / "table_claim_support"
DATA = ROOT / "data" / "multimodal_table_recognition"
GOLD_DIRS = (
    "structure_gold",
    "generalization_gold",
    "context_gold",
    "noise_gold",
    "continuation_gold",
)

GOLD_QUALITY = {
    "status": "ok",
    "reasons": ["gold_structure"],
    "source": "gold_grid",
}

ABSTAIN_VALUES = {
    "",
    "insufficient",
    "insufficientevidence",
    "notfound",
    "none",
    "null",
    "unknown",
    "na",
}

_ROW_COL = re.compile(r"行「([^」]*)」、列「([^」]*)」")
_COORDS = re.compile(r"-r(\d+)c(\d+)$")


def load_cases(path: Path) -> list[dict]:
    return [
        json.loads(line)
        for line in path.read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]


def load_results(path: Path) -> dict[str, dict]:
    if not path.exists():
        return {}
    return {
        item["id"]: item
        for item in (
            json.loads(line)
            for line in path.read_text(encoding="utf-8").splitlines()
            if line.strip()
        )
    }


def norm(text: object) -> str:
    value = "" if text is None else str(text)
    value = unicodedata.normalize("NFKC", value)
    return re.sub(r"\s+", "", value).casefold()


def parse_question_labels(question: str) -> tuple[str, str] | None:
    match = _ROW_COL.search(question or "")
    if match is None:
        return None
    return match.group(1).strip(), match.group(2).strip()


def case_coordinates(case_id: str) -> tuple[int, int] | None:
    match = _COORDS.search(case_id)
    if match is None:
        return None
    return int(match.group(1)), int(match.group(2))


def dense(grid: dict) -> list[list[str]]:
    rows = int(grid.get("n_rows") or 0)
    cols = int(grid.get("n_cols") or 0)
    if rows <= 0 or cols <= 0:
        return []
    out = [["" for _ in range(cols)] for _ in range(rows)]
    for cell in grid.get("cells", []):
        r = int(cell.get("r") or 0)
        c = int(cell.get("c") or 0)
        for dr in range(max(1, int(cell.get("rowspan") or 1))):
            for dc in range(max(1, int(cell.get("colspan") or 1))):
                if r + dr < rows and c + dc < cols:
                    out[r + dr][c + dc] = str(cell.get("value") or "")
    return out


def load_gold_grid(table_id: str, data_dir: Path = DATA) -> dict | None:
    for name in GOLD_DIRS:
        path = data_dir / name / f"{table_id}.json"
        if not path.exists():
            continue
        grid = json.loads(path.read_text(encoding="utf-8"))
        if {"n_rows", "n_cols", "cells"} <= set(grid):
            return grid
    return None


def reconstruct_true_grid(
    raw_text: str, n_cols: int
) -> tuple[list[str], list[list[str]]] | None:
    """Rebuild the true grid from the synthetic raw text.

    Lines are ``label  value_1 ... value_n``.  The label may contain spaces, so
    the last ``n_cols - 1`` tokens are the values.
    """
    lines = [line for line in (raw_text or "").splitlines() if line.strip()]
    if len(lines) < 2:
        return None
    headers = lines[0].split()
    if len(headers) != n_cols:
        return None
    n_values = n_cols - 1
    rows: list[list[str]] = []
    for line in lines[1:]:
        tokens = line.split()
        if len(tokens) <= n_values:
            return None
        rows.append([" ".join(tokens[:-n_values]), *tokens[-n_values:]])
    return headers, rows


def grid_cells(
    table_id: str,
    grid: dict,
    quality: dict | None,
) -> list[TableCell]:
    """Every non-empty data cell, labelled the way ``cell_questions`` was."""
    matrix = dense(grid)
    header_rows = int(grid.get("header_rows") or 0)
    header_cols = int(grid.get("header_cols") or 0)
    if not matrix:
        return []
    cells: list[TableCell] = []
    for r in range(header_rows, len(matrix)):
        for c in range(header_cols, len(matrix[r])):
            value = matrix[r][c]
            if not value.strip():
                continue
            cells.append(
                TableCell(
                    table_id=table_id,
                    row_label=matrix[r][0],
                    col_label=matrix[0][c],
                    value_text=value,
                    table_quality=quality,
                )
            )
    return cells


def true_grid_cells(table_id: str, headers: list[str], rows: list[list[str]]) -> list[TableCell]:
    cells: list[TableCell] = []
    for row in rows:
        for c in range(1, len(headers)):
            value = row[c]
            if not value.strip():
                continue
            cells.append(
                TableCell(
                    table_id=table_id,
                    row_label=row[0],
                    col_label=headers[c],
                    value_text=value,
                    table_quality=GOLD_QUALITY,
                )
            )
    return cells


def label_matches(query: str, label: str) -> bool:
    """Mirror ``lookup_facts``: each "/"-separated part must be a substring."""
    for part in (query or "").split("/"):
        term = norm(part)
        if term and term not in norm(label):
            return False
    return True


def select_cells(cells: list[TableCell], row: str, col: str) -> list[TableCell]:
    return [
        cell
        for cell in cells
        if label_matches(row, cell.row_label) and label_matches(col, cell.col_label)
    ]


def classify_result(result: dict | None) -> str:
    if result is None:
        return "missing"
    if result.get("error"):
        return "error"
    value = result.get("value") or ""
    key = re.sub(r"[\s._-]+", "", norm(value))
    if key in ABSTAIN_VALUES or key.startswith("insufficient"):
        return "abstained"
    return "correct" if result.get("correct") else "wrong"


def exact_cells(case: dict, data_dir: Path) -> tuple[list[TableCell], str | None]:
    coords = case_coordinates(case["id"])
    if coords is None:
        return [], "no_coordinates"
    r, c = coords
    if case["kind"] == "real":
        gold = load_gold_grid(case["table"], data_dir)
        if gold is None:
            return [], "no_gold_grid"
        matrix = dense(gold)
        if r >= len(matrix) or c >= len(matrix[r]) or not matrix[r][c].strip():
            return [], "empty_gold_cell"
        if norm(matrix[r][c]) != norm(case["gold"]):
            return [], "gold_mismatch"
        return [
            TableCell(
                table_id=case["table"],
                row_label=matrix[r][0],
                col_label=matrix[0][c],
                value_text=matrix[r][c],
                table_quality=GOLD_QUALITY,
            )
        ], None
    built = reconstruct_true_grid(case["raw_text"], int(case["grid"]["n_cols"]))
    if built is None:
        return [], "true_grid_unavailable"
    headers, rows = built
    if r == 0 or r - 1 >= len(rows) or c >= len(headers):
        return [], "coordinates_out_of_range"
    row = rows[r - 1]
    if c >= len(row) or not row[c].strip():
        return [], "empty_gold_cell"
    if norm(row[c]) != norm(case["gold"]):
        return [], "gold_mismatch"
    return [
        TableCell(
            table_id=case["table"],
            row_label=row[0],
            col_label=headers[c],
            value_text=row[c],
            table_quality=GOLD_QUALITY,
        )
    ], None


def lookup_cells(case: dict, data_dir: Path) -> tuple[list[TableCell], str | None]:
    labels = parse_question_labels(case["question"])
    if labels is None:
        return [], "no_row_col_labels"
    row, col = labels
    if case["kind"] == "real":
        gold = load_gold_grid(case["table"], data_dir)
        if gold is None:
            return [], "no_gold_grid"
        cells = grid_cells(case["table"], gold, GOLD_QUALITY)
    else:
        built = reconstruct_true_grid(case["raw_text"], int(case["grid"]["n_cols"]))
        if built is None:
            return [], "true_grid_unavailable"
        headers, rows = built
        cells = true_grid_cells(case["table"], headers, rows)
    return select_cells(cells, row, col), None


def corrupted_cells(case: dict) -> tuple[list[TableCell], str | None]:
    if case["kind"] != "synthetic":
        return [], "corrupted_arm_is_synthetic_only"
    labels = parse_question_labels(case["question"])
    if labels is None:
        return [], "no_row_col_labels"
    grid = case["grid"]
    quality = quality_from_grid(grid)
    cells = grid_cells(case["table"], grid, quality)
    return select_cells(cells, labels[0], labels[1]), None


def replay(
    cases: list[dict],
    results: dict[str, dict],
    *,
    arms: tuple[str, ...] = ("exact", "lookup", "corrupted"),
    data_dir: Path = DATA,
) -> list[dict]:
    records: list[dict] = []
    for case in cases:
        result = results.get(case["id"])
        outcome = classify_result(result)
        labels = parse_question_labels(case["question"])
        for arm in arms:
            base = {
                "id": case["id"],
                "arm": arm,
                "kind": case["kind"],
                "table": case["table"],
                "gold": case["gold"],
                "question_labels": list(labels) if labels else None,
                "reader_value": (result or {}).get("value"),
                "reader_correct": (result or {}).get("correct"),
                "reader_outcome": outcome,
            }
            if arm == "exact":
                cells, error = exact_cells(case, data_dir)
            elif arm == "lookup":
                cells, error = lookup_cells(case, data_dir)
            elif arm == "corrupted":
                cells, error = corrupted_cells(case)
            else:
                raise ValueError(f"unknown arm: {arm}")
            if error is not None:
                records.append(
                    {
                        **base,
                        "outcome": "skipped",
                        "skip_reason": error,
                        "candidates": 0,
                        "status": None,
                        "reason": None,
                        "table_check": None,
                    }
                )
                continue
            if outcome in {"error", "missing"}:
                records.append(
                    {
                        **base,
                        "outcome": outcome,
                        "skip_reason": None,
                        "candidates": len(cells),
                        "candidate_values": sorted(
                            {cell.value_text for cell in cells}
                        )[:10],
                        "status": None,
                        "reason": None,
                        "table_check": None,
                    }
                )
                continue
            claim_value = (result or {}).get("value") or None
            claim_text = (result or {}).get("value") or (result or {}).get("answer") or ""
            assessment = assess_table_claim(
                claim_text,
                TableClaim(
                    table_id=case["table"],
                    row=labels[0],
                    col=labels[1],
                    value=claim_value,
                ),
                cells,
            )
            records.append(
                {
                    **base,
                    "outcome": outcome,
                    "skip_reason": None,
                    "candidates": len(cells),
                    "candidate_values": sorted({cell.value_text for cell in cells})[:10],
                    "status": assessment["status"],
                    "reason": assessment["reason"],
                    "table_check": assessment.get("table_check"),
                }
            )
    return records


def summarize(records: list[dict], arm: str) -> dict:
    rows = [record for record in records if record["arm"] == arm]
    skipped = [record for record in rows if record["outcome"] == "skipped"]
    replayed = [record for record in rows if record["outcome"] != "skipped"]
    errors = [record for record in replayed if record["outcome"] == "error"]
    abstained = [record for record in replayed if record["outcome"] == "abstained"]
    answered = [
        record for record in replayed if record["outcome"] in {"correct", "wrong"}
    ]
    correct = [record for record in answered if record["outcome"] == "correct"]
    wrong = [record for record in answered if record["outcome"] == "wrong"]
    correct_supported = [
        record for record in correct if record["status"] == "supported"
    ]
    correct_not_supported = [
        record for record in correct if record["status"] != "supported"
    ]
    wrong_supported = [
        record for record in wrong if record["status"] == "supported"
    ]
    wrong_rejected = [
        record for record in wrong if record["status"] != "supported"
    ]

    def brief(items: list[dict]) -> list[dict]:
        return [
            {
                "id": item["id"],
                "reader_value": item["reader_value"],
                "gold": item["gold"],
                "candidates": item["candidates"],
                "candidate_values": item.get("candidate_values", []),
                "status": item["status"],
                "reason": item["reason"],
            }
            for item in items
        ]

    return {
        "total": len(rows),
        "replayed": len(replayed),
        "skipped": len(skipped),
        "skip_reasons": dict(Counter(item["skip_reason"] for item in skipped)),
        "errors": len(errors),
        "abstained": len(abstained),
        "answered": len(answered),
        "correct": len(correct),
        "wrong": len(wrong),
        "correct_supported": len(correct_supported),
        "correct_not_supported": brief(correct_not_supported),
        "wrong_supported": brief(wrong_supported),
        "wrong_rejected": len(wrong_rejected),
        "wrong_rejected_cases": brief(wrong_rejected),
        "answered_rejected": brief(correct_not_supported + wrong_rejected),
        "status_counts": dict(
            Counter(record["status"] for record in answered if record["status"])
        ),
        "reason_counts": dict(
            Counter(
                record["reason"]
                for record in answered
                if record.get("reason")
            )
        ),
        "abstained_cases": brief(abstained),
        "error_cases": [item["id"] for item in errors],
    }


def print_arm(name: str, summary: dict) -> None:
    print(f"== {name} ==")
    print(
        f"replayed {summary['replayed']} (skipped {summary['skipped']}, "
        f"errors {summary['errors']}, abstained {summary['abstained']})"
    )
    if summary["skip_reasons"]:
        print(f"skip reasons: {summary['skip_reasons']}")
    print(
        f"correct supported: {summary['correct_supported']}/"
        f"{summary['correct']}"
    )
    print(
        f"wrong rejected: {summary['wrong_rejected']}/"
        f"{summary['wrong']} (wrong still supported: "
        f"{len(summary['wrong_supported'])})"
    )
    for item in summary["wrong_rejected_cases"]:
        print(
            f"  rejected {item['id']}: value={item['reader_value']!r} "
            f"gold={item['gold']!r} candidates={item['candidates']} "
            f"-> {item['status']}/{item['reason']}"
        )
    for item in summary["wrong_supported"]:
        print(
            f"  STILL SUPPORTED {item['id']}: value={item['reader_value']!r} "
            f"gold={item['gold']!r} -> {item['status']}/{item['reason']}"
        )
    for item in summary["correct_not_supported"]:
        print(
            f"  correct downgraded {item['id']}: value={item['reader_value']!r} "
            f"gold={item['gold']!r} candidates={item['candidates']} "
            f"-> {item['status']}/{item['reason']}"
        )
    print()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--cases", type=Path, default=DEFAULT_CASES)
    parser.add_argument("--results", type=Path, default=DEFAULT_RESULTS)
    parser.add_argument("--out", type=Path, default=DEFAULT_OUT)
    parser.add_argument("--data", type=Path, default=DATA)
    parser.add_argument("--limit", type=int, default=None)
    parser.add_argument("--json", action="store_true", dest="as_json")
    args = parser.parse_args(argv)

    if not args.cases.is_file():
        print(f"ERROR: cases file not found: {args.cases}", file=sys.stderr)
        return 1
    cases = load_cases(args.cases)
    if args.limit:
        cases = cases[: args.limit]
    results = load_results(args.results)
    if not results:
        print(
            f"WARNING: no reader results at {args.results}; replay is empty",
            file=sys.stderr,
        )

    records = replay(cases, results, data_dir=args.data)
    arms = ("exact", "lookup", "corrupted")
    summaries = {arm: summarize(records, arm) for arm in arms}

    args.out.mkdir(parents=True, exist_ok=True)
    results_path = args.out / "results.jsonl"
    with results_path.open("w", encoding="utf-8") as handle:
        for record in records:
            handle.write(json.dumps(record, ensure_ascii=False) + "\n")
    summary_path = args.out / "summary.json"
    summary_path.write_text(
        json.dumps(summaries, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )

    payload = {"arms": summaries, "records": records}
    if args.as_json:
        print(json.dumps(payload, ensure_ascii=False, indent=2))
    else:
        print(f"cases: {len(cases)}; reader results: {len(results)}")
        for arm in arms:
            print_arm(arm, summaries[arm])
        print(f"wrote {results_path}")
        print(f"wrote {summary_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
