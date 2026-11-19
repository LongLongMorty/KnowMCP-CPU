#!/usr/bin/env python3
"""Measure whether a table split across pages is merged into one logical table.

``009.pdf`` is one 98-row table spread over 8 pages.  Every page repeats the
header, so the hard part is not the header itself but:

- one logical table id instead of eight;
- row indices that continue across page boundaries;
- the merged first column (第一类 ... 第十类) forward-filled onto every row.

    python scripts/table_continuation_eval.py \
        --gold data/multimodal_table_recognition/continuation_gold/009.json
    python scripts/table_continuation_eval.py --gold ... --fix
"""

from __future__ import annotations

import argparse
import json
import re
import sys
import unicodedata
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

import pymupdf  # noqa: E402

DEFAULT_DIR = ROOT / "data" / "multimodal_table_recognition"


def norm(text) -> str:
    text = unicodedata.normalize("NFKC", str(text or ""))
    return re.sub(r"\s+", "", text).casefold()


def parse_pages(file: str, pages: list[int]) -> list[list[list[str]]]:
    grids = []
    with pymupdf.open(DEFAULT_DIR / "files" / file) as document:
        for page in pages:
            tables = document[int(page) - 1].find_tables().tables
            grids.append(
                [[str(cell or "").strip() for cell in row] for row in tables[0].extract()]
                if tables else []
            )
    return grids


def _header_matches(grid: list[list[str]], header: list[str]) -> bool:
    return bool(grid) and [norm(cell) for cell in grid[0]] == [norm(cell) for cell in header]


def _seq_values(grids: list[list[list[str]]], header: list[str]) -> list[int]:
    values = []
    for grid in grids:
        rows = grid[1:] if _header_matches(grid, header) else grid
        for row in rows:
            if len(row) > 1 and str(row[1]).strip().isdigit():
                values.append(int(str(row[1]).strip()))
    return values


def _seq_continuous(values: list[int]) -> bool:
    return bool(values) and values == list(range(values[0], values[0] + len(values)))


def baseline(grids: list[list[list[str]]], header: list[str]) -> dict:
    tables = [grid for grid in grids if grid]
    rows = sum(len(grid) - 1 for grid in tables)
    section_rows = sum(
        1 for grid in tables for row in grid[1:] if str(row[0]).strip()
    )
    values = _seq_values(grids, header)
    return {
        "tables": len(tables),
        "rows": rows,
        "row_index_starts": [0] * len(tables),
        "row_index_continuity": len(tables) == 1,
        "section_fill_rate": section_rows / max(rows, 1),
        "seq_continuity": _seq_continuous(values),
        "header_pages": sum(1 for grid in tables if _header_matches(grid, header)),
    }


def merge(grids: list[list[list[str]]], header: list[str]) -> list[list[str]]:
    merged: list[list[str]] = []
    for grid in grids:
        if not grid:
            continue
        rows = grid[1:] if _header_matches(grid, header) else grid
        merged.extend([list(row) for row in rows])
    last = ""
    for row in merged:
        if str(row[0]).strip():
            last = str(row[0]).strip()
        else:
            row[0] = last
    return merged


def fixed(grids: list[list[list[str]]], header: list[str]) -> dict:
    merged = merge(grids, header)
    values = _seq_values([merged], header)
    return {
        "tables": 1 if merged else 0,
        "rows": len(merged),
        "row_index_starts": [0],
        "row_index_continuity": bool(merged),
        "section_fill_rate": sum(1 for row in merged if str(row[0]).strip()) / max(len(merged), 1),
        "seq_continuity": _seq_continuous(values),
        "header_pages": sum(1 for grid in grids if _header_matches(grid, header)),
    }


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.split("\n", 1)[0])
    ap.add_argument("--gold", required=True)
    ap.add_argument("--fix", action="store_true")
    ap.add_argument("--json", action="store_true")
    args = ap.parse_args()

    gold = json.loads(Path(args.gold).read_text(encoding="utf-8"))
    grids = parse_pages(gold["file"], gold["pages"])
    base = baseline(grids, gold["header"])
    merged = fixed(grids, gold["header"]) if args.fix else None

    result = {"table_id": gold["table_id"], "baseline": base, "fixed": merged}
    if args.json:
        print(json.dumps(result, ensure_ascii=False, indent=1))
        return
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(errors="replace")

    def line(name: str, metrics: dict) -> str:
        return (
            f"  {name:9s} tables={metrics['tables']} rows={metrics['rows']} "
            f"row_continuity={metrics['row_index_continuity']} "
            f"section_fill={metrics['section_fill_rate']:.3f} "
            f"seq_continuity={metrics['seq_continuity']} "
            f"header_pages={metrics['header_pages']}"
        )

    print(f"table={gold['table_id']} pages={len(gold['pages'])}")
    print(line("baseline", base))
    if merged:
        print(line("+merge", merged))


if __name__ == "__main__":
    main()
