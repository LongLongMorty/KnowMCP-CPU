#!/usr/bin/env python3
"""Evaluate table structure with cell triplets.

A table is a logical grid.  ``expand()`` turns it into a dense grid so that a
system which keeps ``rowspan``/``colspan`` and one which expands merges are
compared in the same coordinate system.  Each non-header cell becomes a
triplet::

    (row header path, column header path, cell value)

Example: ``("一、账面原值/1. 期初余额", "期末余额/账面价值", "161,545,571.17")``.

    python scripts/table_structure_eval.py \
        --gold data/multimodal_table_recognition/structure_gold/010.json \
        --pred data/multimodal_table_recognition/structure_pred/010.json

Reports strict and soft triplet P/R/F1, plus a cell-level P/R/F1.  Soft matching
uses a character-level similarity ratio so long card text is not punished for a
single OCR slip; strict matching is the headline number.
"""

from __future__ import annotations

import argparse
import json
import re
import unicodedata
from dataclasses import dataclass, field
from difflib import SequenceMatcher
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_DIR = ROOT / "data" / "multimodal_table_recognition"


def norm_text(value) -> str:
    text = unicodedata.normalize("NFKC", str(value if value is not None else ""))
    text = text.replace("－", "-").replace("—", "-").replace("–", "-")
    text = re.sub(r"\s+", "", text)
    return text.casefold()


def norm_path(value) -> str:
    """Header identity without separators: ``9:30-12:00`` == ``9:30 12:00``.

    ``/`` is kept as the level separator so ``期末余额/金额`` stays distinct
    from a single header called ``期末余额金额``.
    """
    parts = [
        re.sub(r"[^0-9a-z\u4e00-\u9fff]+", "", part)
        for part in norm_text(value).split("/")
    ]
    return "/".join(part for part in parts if part)


@dataclass
class Cell:
    r: int
    c: int
    value: str | None
    rowspan: int = 1
    colspan: int = 1
    is_header: bool = False


@dataclass
class Grid:
    table_id: str
    n_rows: int
    n_cols: int
    header_rows: int = 0
    header_cols: int = 0
    cells: list[Cell] = field(default_factory=list)

    @classmethod
    def load(cls, path: Path) -> Grid:
        data = json.loads(path.read_text(encoding="utf-8"))
        return cls(
            table_id=data.get("table_id", path.stem),
            n_rows=int(data["n_rows"]),
            n_cols=int(data["n_cols"]),
            header_rows=int(data.get("header_rows", 0)),
            header_cols=int(data.get("header_cols", 0)),
            cells=[Cell(**cell) for cell in data.get("cells", [])],
        )


def expand(grid: Grid) -> tuple[list[list[str | None]], list[list[bool]]]:
    """Dense value/header matrices; merges are duplicated across their span."""
    values: list[list[str | None]] = [[None] * grid.n_cols for _ in range(grid.n_rows)]
    header: list[list[bool]] = [[False] * grid.n_cols for _ in range(grid.n_rows)]
    for cell in grid.cells:
        if not (0 <= cell.r < grid.n_rows and 0 <= cell.c < grid.n_cols):
            raise ValueError(f"{grid.table_id}: cell out of range ({cell.r},{cell.c})")
        for dr in range(max(1, cell.rowspan)):
            for dc in range(max(1, cell.colspan)):
                r, c = cell.r + dr, cell.c + dc
                if r >= grid.n_rows or c >= grid.n_cols:
                    raise ValueError(f"{grid.table_id}: span out of range at ({cell.r},{cell.c})")
                if values[r][c] not in (None, "") and values[r][c] != cell.value:
                    # Malformed prediction: keep the first value instead of
                    # aborting the whole report.
                    continue
                values[r][c] = cell.value
                header[r][c] = cell.is_header
    return values, header


def triplets(grid: Grid) -> set[tuple[str, str, str]]:
    values, header = expand(grid)
    result: set[tuple[str, str, str]] = set()
    for r in range(grid.n_rows):
        if r < grid.header_rows:
            continue
        for c in range(grid.n_cols):
            if c < grid.header_cols:
                continue
            value = values[r][c]
            if value is None or not str(value).strip():
                continue
            row_parts = [values[r][k] for k in range(grid.header_cols) if values[r][k]]
            col_parts = [values[k][c] for k in range(grid.header_rows) if values[k][c]]
            row_path = "/".join(str(part) for part in row_parts) or f"#r{r}"
            col_path = "/".join(str(part) for part in col_parts) or f"#c{c}"
            result.add((norm_path(row_path), norm_path(col_path), norm_text(value)))
    return result


def cell_values(grid: Grid) -> dict[tuple[int, int], str]:
    values, header = expand(grid)
    result = {}
    for r in range(grid.n_rows):
        for c in range(grid.n_cols):
            if r < grid.header_rows or c < grid.header_cols:
                continue
            if header[r][c]:
                continue
            value = values[r][c]
            if value is not None and str(value).strip():
                result[(r, c)] = norm_text(value)
    return result


def _similar(a: str, b: str) -> float:
    if a == b:
        return 1.0
    return SequenceMatcher(None, a, b).ratio()


def match_sets(gold: set, pred: set, *, threshold: float) -> tuple[int, int, int]:
    """Greedy one-to-one matching; exact first, then soft similarity."""
    gold_list = list(gold)
    used = [False] * len(gold_list)
    hits = 0
    for item in pred:
        for i, candidate in enumerate(gold_list):
            if used[i]:
                continue
            if item == candidate:
                used[i] = True
                hits += 1
                break
        else:
            best_i, best = -1, 0.0
            for i, candidate in enumerate(gold_list):
                if used[i]:
                    continue
                # Same row/column path is required for a soft match.
                if item[:2] != candidate[:2]:
                    continue
                score = _similar(item[2], candidate[2])
                if score > best:
                    best_i, best = i, score
            if best >= threshold:
                used[best_i] = True
                hits += 1
    return hits, len(pred), len(gold_list)


def prf(hits: int, pred: int, gold: int) -> tuple[float, float, float]:
    precision = hits / pred if pred else 0.0
    recall = hits / gold if gold else 0.0
    f1 = 2 * precision * recall / (precision + recall) if precision + recall else 0.0
    return precision, recall, f1


def evaluate(gold: Grid, pred: Grid, *, threshold: float = 0.8) -> dict:
    g_trip, p_trip = triplets(gold), triplets(pred)
    strict = prf(*match_sets(g_trip, p_trip, threshold=1.01))
    soft = prf(*match_sets(g_trip, p_trip, threshold=threshold))

    g_cells, p_cells = cell_values(gold), cell_values(pred)
    g_set = {(r, c, v) for (r, c), v in g_cells.items()}
    p_set = {(r, c, v) for (r, c), v in p_cells.items()}
    cell = prf(*match_sets(g_set, p_set, threshold=threshold))

    return {
        "table_id": gold.table_id,
        "gold": {"rows": gold.n_rows, "cols": gold.n_cols, "triplets": len(g_trip)},
        "pred": {"rows": pred.n_rows, "cols": pred.n_cols, "triplets": len(p_trip)},
        "triplet_strict": dict(zip(("precision", "recall", "f1"), strict, strict=False)),
        "triplet_soft": dict(zip(("precision", "recall", "f1"), soft, strict=False)),
        "cell": dict(zip(("precision", "recall", "f1"), cell, strict=False)),
    }


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.split("\n", 1)[0])
    ap.add_argument("--gold", required=True)
    ap.add_argument("--pred", required=True)
    ap.add_argument("--threshold", type=float, default=0.8)
    ap.add_argument("--json", action="store_true")
    args = ap.parse_args()

    gold = Grid.load(Path(args.gold))
    pred = Grid.load(Path(args.pred))
    result = evaluate(gold, pred, threshold=args.threshold)

    if args.json:
        print(json.dumps(result, ensure_ascii=False, indent=1))
        return
    print(f"table={result['table_id']}  gold={result['gold']}  pred={result['pred']}")
    for key in ("triplet_strict", "triplet_soft", "cell"):
        metrics = result[key]
        print(f"  {key:16s} P={metrics['precision']:.3f} "
              f"R={metrics['recall']:.3f} F1={metrics['f1']:.3f}")


if __name__ == "__main__":
    main()
