#!/usr/bin/env python3
"""Generate controlled adversarial cases for the table_quality reader test.

The pilot on real tables found no discriminating cases: when the parsed grid is
wrong, the raw OCR is usually wrong in the same way.  This generator removes
that confound by building tables where:

- the raw OCR text is correct and in reading order;
- the grid is wrong in a *silent* way (values in the wrong column, but the row
  still sums correctly), so a grid-trusting reader gives a plausible wrong
  number instead of abstaining.

Corruptions
-----------
shift  quarters move one column right, YTD is recomputed to stay consistent
swap   3Q2017 and 4Q2017 swap values, YTD is unchanged and still correct

Output matches the case format used by ``eval_table_quality_reader.py`` so the
same ``probe`` and ``report`` stages apply.

Usage::

    python scripts/make_table_quality_adversarial.py
    python scripts/make_table_quality_adversarial.py --tables 10 --out <dir>
"""

from __future__ import annotations

import argparse
import json
import random
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_OUT = ROOT / "data" / "multimodal_table_recognition" / "quality_reader_adversarial"

HEADERS = ("Item", "1Q2017", "2Q2017", "3Q2017", "4Q2017", "YTD")
ROW_LABELS = (
    "Wrong Dose",
    "Wrong Time",
    "Omission",
    "Wrong Patient",
    "Wrong Drug",
    "Wrong Form",
    "Expired Drug",
    "Procedure Not Followed",
)

QUALITY = {
    "status": "review",
    "reasons": ["image_table_review_policy", "low_row_density"],
    "confidence": 0.84,
    "strategy": "box",
    "coverage": 1.0,
    "row_density": 0.42,
    "source": "image_grid",
}


def make_values(seed: int) -> list[list[int]]:
    rng = random.Random(seed)
    rows = []
    for _ in ROW_LABELS:
        quarters = rng.sample(range(3, 96), 4)
        rows.append(quarters)
    return rows


def true_row(values: list[int]) -> list[int]:
    return [*values, sum(values)]


def shifted_row(values: list[int]) -> list[int]:
    # 0, v1, v2, v3 -> YTD = v1 + v2 + v3.  The row still sums correctly.
    moved = [0, values[0], values[1], values[2]]
    return [*moved, sum(moved)]


def swapped_row(values: list[int]) -> list[int]:
    swapped = [values[0], values[1], values[3], values[2]]
    return [*swapped, sum(swapped)]


def raw_text(values: list[list[int]]) -> str:
    lines = ["  ".join(HEADERS)]
    for label, row in zip(ROW_LABELS, values, strict=True):
        lines.append("  ".join([label, *(str(item) for item in true_row(row))]))
    return "\n".join(lines)


def grid_doc(rows: list[list[int]]) -> dict:
    cells = [{"r": 0, "c": 0, "value": "Item", "rowspan": 1, "colspan": 1}]
    for c, header in enumerate(HEADERS[1:], start=1):
        cells.append({"r": 0, "c": c, "value": header, "rowspan": 1, "colspan": 1})
    for r, (label, row) in enumerate(zip(ROW_LABELS, rows, strict=True), start=1):
        cells.append({"r": r, "c": 0, "value": label, "rowspan": 1, "colspan": 1})
        for c, value in enumerate(row, start=1):
            cells.append({"r": r, "c": c, "value": str(value), "rowspan": 1, "colspan": 1})
    return {
        "n_rows": len(rows) + 1,
        "n_cols": len(HEADERS),
        "header_rows": 1,
        "header_cols": 1,
        "cells": cells,
    }


def build(out_dir: Path, table_count: int) -> Path:
    out_dir.mkdir(parents=True, exist_ok=True)
    cases: list[dict] = []
    for index in range(table_count):
        table_id = f"syn-{index + 1:02d}"
        mode = "shift" if index % 2 == 0 else "swap"
        values = make_values(seed=1000 + index)
        if mode == "shift":
            rows = [shifted_row(row) for row in values]
            picks = ((1, 3), (5, 2))
        else:
            rows = [swapped_row(row) for row in values]
            picks = ((1, 3), (5, 4))
        grid = grid_doc(rows)
        for row_index, column in picks:
            label = ROW_LABELS[row_index - 1]
            true_value = true_row(values[row_index - 1])[column - 1]
            grid_value = rows[row_index - 1][column - 1]
            assert str(grid_value) != str(true_value), (table_id, row_index, column)
            cases.append(
                {
                    "case_id": f"{table_id}-{mode}-r{row_index}c{column}",
                    "table": table_id,
                    "question": (
                        f"在表格中，行「{label}」、列「{HEADERS[column]}」"
                        "对应的值是多少？只回答该单元格的内容。"
                    ),
                    "gold": str(true_value),
                    "source": f"synthetic-{mode}",
                    "file": f"{table_id}.png",
                    "evidence": {
                        "raw_text": raw_text(values),
                        "grid": grid,
                        "quality": QUALITY,
                    },
                }
            )

    cases_path = out_dir / "cases.jsonl"
    with cases_path.open("w", encoding="utf-8") as handle:
        for case in cases:
            handle.write(json.dumps(case, ensure_ascii=False) + "\n")
    return cases_path


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, default=DEFAULT_OUT)
    parser.add_argument("--tables", type=int, default=10)
    args = parser.parse_args(argv)
    path = build(args.out, args.tables)
    count = sum(1 for line in path.read_text(encoding="utf-8").splitlines() if line.strip())
    print(f"wrote {count} cases -> {path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
