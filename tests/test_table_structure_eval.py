from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

from table_structure_eval import Cell, Grid, evaluate, triplets  # noqa: E402


def _merged_grid() -> Grid:
    return Grid(
        "t", 3, 3, header_rows=1, header_cols=0,
        cells=[
            Cell(0, 0, "A", is_header=True),
            Cell(0, 1, "B", is_header=True),
            Cell(0, 2, "C", is_header=True),
            Cell(1, 0, "x", rowspan=2, colspan=2),
            Cell(1, 2, "y"),
            Cell(2, 2, "z"),
        ],
    )


def test_merge_expands_to_every_covered_cell() -> None:
    result = triplets(_merged_grid())
    assert result == {
        ("r1", "a", "x"),
        ("r1", "b", "x"),
        ("r2", "a", "x"),
        ("r2", "b", "x"),
        ("r1", "c", "y"),
        ("r2", "c", "z"),
    }


def test_identical_grid_scores_one() -> None:
    grid = _merged_grid()
    metrics = evaluate(grid, grid)
    assert metrics["triplet_strict"]["f1"] == 1.0
    assert metrics["cell"]["f1"] == 1.0


def test_unexpanded_merge_loses_recall() -> None:
    gold = _merged_grid()
    pred = Grid(
        "t", 3, 3, header_rows=1, header_cols=0,
        cells=[
            Cell(0, 0, "A", is_header=True),
            Cell(0, 1, "B", is_header=True),
            Cell(0, 2, "C", is_header=True),
            Cell(1, 0, "x"),  # span not recovered
            Cell(1, 2, "y"),
            Cell(2, 2, "z"),
        ],
    )
    metrics = evaluate(gold, pred)
    assert metrics["triplet_strict"]["recall"] == 0.5
    assert metrics["triplet_strict"]["precision"] == 1.0


def test_multi_level_header_path_keeps_all_ancestors() -> None:
    grid = Grid(
        "t", 3, 2, header_rows=2, header_cols=0,
        cells=[
            Cell(0, 0, "期末余额", colspan=2, is_header=True),
            Cell(1, 0, "金额", is_header=True),
            Cell(1, 1, "比例", is_header=True),
            Cell(2, 0, "100"),
            Cell(2, 1, "50"),
        ],
    )
    result = triplets(grid)
    assert ("r2", "期末余额/金额", "100") in result
    assert ("r2", "期末余额/比例", "50") in result


def test_row_header_path_uses_time_column() -> None:
    grid = Grid(
        "t", 2, 2, header_rows=1, header_cols=1,
        cells=[
            Cell(0, 0, "时间", is_header=True),
            Cell(0, 1, "Day 1", is_header=True),
            Cell(1, 0, "9:30-12:00", is_header=True),
            Cell(1, 1, "主题"),
        ],
    )
    assert ("9301200", "day1", "主题") in triplets(grid)

