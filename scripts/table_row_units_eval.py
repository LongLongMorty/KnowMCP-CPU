#!/usr/bin/env python3
"""Measure row-level time units (minutes/hours) on 010's schedule.

The time column stores ``9:30-12:00`` (gold) or ``9:30\\n12:00`` (OCR grid), but
the question asks for a duration in minutes.  This script checks whether each
time row carries its duration, before and after annotating the time cell.

    python scripts/table_row_units_eval.py \
        --gold data/multimodal_table_recognition/structure_gold/010.json \
        --pred data/multimodal_table_recognition/structure_pred/010.merged.json
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "scripts"))

from table_structure_eval import Grid, expand  # noqa: E402

from knowmcp.parsers.table_context import annotate_durations  # noqa: E402


def _row_text(values: list[list[str | None]], row: int, *, annotate: bool) -> str:
    if row >= len(values):
        return ""
    cells = []
    for value in values[row]:
        if value is None or not str(value).strip():
            continue
        text = str(value)
        cells.append(annotate_durations(text, pair_times=True) if annotate else text)
    return " ".join(cells)


def evaluate(gold: dict, pred: Grid) -> dict:
    values, _ = expand(pred)
    rows = gold.get("row_units") or []
    baseline = fixed = 0
    details = []
    for unit in rows:
        row = int(unit["row"])
        duration = str(unit["duration"])
        label = unit["unit"]
        before = _row_text(values, row, annotate=False)
        after = _row_text(values, row, annotate=True)
        hit_before = duration in before and label in before
        hit_after = duration in after and label in after
        baseline += hit_before
        fixed += hit_after
        details.append({
            "row": row,
            "duration": unit["duration"],
            "baseline": hit_before,
            "annotated": hit_after,
        })
    total = max(len(rows), 1)
    return {
        "table_id": gold["table_id"],
        "rows": len(rows),
        "baseline_rate": baseline / total,
        "annotated_rate": fixed / total,
        "details": details,
    }


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.split("\n", 1)[0])
    ap.add_argument("--gold", required=True)
    ap.add_argument("--pred", required=True)
    ap.add_argument("--json", action="store_true")
    args = ap.parse_args()

    gold = json.loads(Path(args.gold).read_text(encoding="utf-8"))
    result = evaluate(gold, Grid.load(Path(args.pred)))
    if args.json:
        print(json.dumps(result, ensure_ascii=False, indent=1))
        return
    print(f"table={result['table_id']} rows={result['rows']}")
    print(f"  baseline   {result['baseline_rate']:.3f}")
    print(f"  +annotate  {result['annotated_rate']:.3f}")
    for item in result["details"]:
        print(f"    row {item['row']}: {item['duration']} min "
              f"baseline={item['baseline']} annotated={item['annotated']}")


if __name__ == "__main__":
    main()
