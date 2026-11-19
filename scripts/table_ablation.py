#!/usr/bin/env python3
"""Ablate the table-specific heuristics on dev + held-out tables.

For each heuristic, disable it (monkeypatch the grid module), re-run
``parse_grid`` on the same OCR lines, and compare the Cell Triplet F1.

    python scripts/table_ablation.py

A heuristic that only helps a dev table and does nothing (or hurts) on the
held-out tables is an overfit rule, not a general improvement.
"""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "scripts"))

from table_structure_baseline import SCALES, _prepare_image  # noqa: E402
from table_structure_eval import Cell, Grid, evaluate  # noqa: E402

import knowmcp.ocr.grid as G  # noqa: E402
from knowmcp.ocr.rapidocr import RapidOcrEngine  # noqa: E402

DS = ROOT / "data" / "multimodal_table_recognition"
TABLES = [
    ("010", "010.png", "structure_gold/010.json", "schedule"),
    ("020", "020.png", "structure_gold/020.json", "budget"),
    ("028", "028.jpg", "structure_gold/028.json", "general"),
    ("089", "089.png", "structure_gold/089.json", "general"),
    ("024", "024.png", "generalization_gold/024.json", "general"),
    ("026", "026.png", "generalization_gold/026.json", "general"),
]
HEURISTICS = (
    "none",
    "no_unit",
    "no_year",
    "no_header_long",
    "no_header_label",
    "no_section_merge",
    "no_full_width",
)


def _to_eval_grid(grid: G.TableGrid) -> Grid:
    return Grid(
        table_id="pred",
        n_rows=grid.n_rows,
        n_cols=grid.n_cols,
        header_rows=grid.header_rows,
        header_cols=grid.header_cols,
        cells=[
            Cell(cell.r, cell.c, cell.value, cell.rowspan, cell.colspan)
            for cell in grid.cells
        ],
    )


def _old_header_rows(values, max_rows: int = 3, *, budget: bool = False) -> int:
    count = 0
    for row in values[:max_rows]:
        filled = [value for value in row if value and value.strip()]
        if len(filled) < 2:
            break
        if any(len(value) > 12 for value in filled):
            break
        if all(value.replace(",", "").replace(".", "").isdigit() for value in filled):
            break
        count += 1
    return count


def _old_header_cols(values, *, budget: bool = False) -> int:
    if not values or not values[0]:
        return 0
    first = [row[0] for row in values if row[0] and row[0].strip()]
    if len(first) < 2:
        return 0
    time_like = sum(1 for value in first if ":" in value or "：" in value)
    short = sum(1 for value in first if len(value) <= 10)
    return 1 if time_like >= 2 or short >= max(2, len(first) * 0.7) else 0


def main() -> None:
    engine = RapidOcrEngine(num_threads=2)
    cached = {}
    for table, file, gold, profile in TABLES:
        path = DS / "files" / file
        scale = SCALES[file]
        cached[table] = (
            engine.image_to_lines(_prepare_image(path, scale)),
            path,
            scale,
            Grid.load(DS / gold),
            profile,
        )

    original = {
        name: getattr(G, name)
        for name in (
            "_drop_unit_row",
            "_drop_year_row",
            "_header_rows",
            "_header_cols",
            "_time_like_column",
            "_full_width_merge",
        )
    }

    def restore() -> None:
        for name, function in original.items():
            setattr(G, name, function)

    def patch(kind: str) -> None:
        restore()
        if kind == "no_unit":
            G._drop_unit_row = lambda values: values
        elif kind == "no_year":
            G._drop_year_row = lambda values: values
        elif kind == "no_header_long":
            G._header_rows = _old_header_rows
        elif kind == "no_header_label":
            G._header_cols = _old_header_cols
        elif kind == "no_section_merge":
            G._time_like_column = lambda values, header_cols: False
        elif kind == "no_full_width":
            G._full_width_merge = lambda grid, values: grid

    results: dict[str, dict[str, float]] = {}
    for kind in HEURISTICS:
        patch(kind)
        results[kind] = {}
        for table, (lines, path, scale, gold, profile) in cached.items():
            grid = G.parse_grid(
                lines, image_path=path, scale=scale, merge=True, profile=profile
            )
            if grid is None:
                results[kind][table] = 0.0
                continue
            metrics = evaluate(gold, _to_eval_grid(grid))
            results[kind][table] = metrics["triplet_strict"]["f1"]
    restore()

    print("table  " + "  ".join(f"{name:>16s}" for name in HEURISTICS))
    for table, *_ in TABLES:
        values = [results[name][table] for name in HEURISTICS]
        print(f"{table:5s}  " + "  ".join(f"{value:16.3f}" for value in values))

    print("\ndelta vs none:")
    for name in HEURISTICS[1:]:
        deltas = [
            f"{table}:{results[name][table] - results['none'][table]:+.3f}"
            for table, *_ in TABLES
            if abs(results[name][table] - results["none"][table]) > 0.001
        ]
        print(f"  {name:18s} " + (", ".join(deltas) if deltas else "no change"))


if __name__ == "__main__":
    main()
