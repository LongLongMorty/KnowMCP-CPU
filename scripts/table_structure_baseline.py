#!/usr/bin/env python3
"""Baseline table-structure parser for the two pilot images.

This is deliberately simple: OCR lines are assigned to a dense grid using the
header row / time column as the column and row boundaries.  It does **not**
recover merges, so the triplet metric will show exactly that gap.

    python scripts/table_structure_baseline.py --image 010.png
    python scripts/table_structure_baseline.py --image 089.png
"""

from __future__ import annotations

import argparse
import json
import sys
from bisect import bisect_right
from collections import defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from knowmcp.ocr.rapidocr import RapidOcrEngine  # noqa: E402

DS = ROOT / "data" / "multimodal_table_recognition"
OUT = DS / "structure_pred"

# Boundaries were read off the rendered image: the Day header boxes for 010,
# the black grid lines for 089.  They are parser input, not gold values.
LAYOUTS = {
    "010.png": {
        "x": [0, 190, 429, 710, 989, 1269, 1549, 1831],
        "y": [0, 90, 140, 370, 460, 820, 930, 1100, 1200, 1311],
        "header_rows": 2,
        "header_cols": 1,
        "scale": 1,
    },
    "089.png": {
        "x": [2, 67, 132, 197, 262, 327, 392, 454],
        "y": [2, 25, 48, 71, 94, 117, 140, 163, 186, 209, 232, 255, 278,
              301, 324, 347, 370, 393, 416, 436],
        "header_rows": 0,
        "header_cols": 0,
        "scale": 3,
    },
}


def _prepare_image(path: Path, scale: int) -> bytes:
    if scale == 1:
        return path.read_bytes()
    from PIL import Image

    with Image.open(path) as image:
        resized = image.resize(
            (image.width * scale, image.height * scale), Image.Resampling.LANCZOS
        )
    tmp = OUT / f".{path.stem}.x{scale}.png"
    tmp.parent.mkdir(parents=True, exist_ok=True)
    resized.save(tmp)
    return tmp.read_bytes()


def _merge_full_width_rows(cells: list[dict], n_rows: int, n_cols: int,
                           header_rows: int, header_cols: int) -> list[dict]:
    """A row with a single data cell is a full-width merge (010's lunch rows)."""
    by_row: dict[int, list[dict]] = defaultdict(list)
    for cell in cells:
        by_row[cell["r"]].append(cell)
    merged: list[dict] = []
    for r in range(n_rows):
        row = by_row.get(r, [])
        data = [cell for cell in row if cell["c"] >= header_cols]
        header = [cell for cell in row if cell["c"] < header_cols]
        # A single card at the first data column is a legitimate narrow cell;
        # a single card further right is the centred text of a full-width row.
        if r >= header_rows and len(data) == 1 and data[0]["c"] != header_cols:
            merged.extend(header)
            merged.append({
                "r": r,
                "c": header_cols,
                "value": data[0]["value"],
                "colspan": n_cols - header_cols,
            })
        else:
            merged.extend(row)
    return merged


def _merge_regions(image: str, cells: list[dict], xs: list[int], ys: list[int]) -> list[dict]:
    """Grow each value to the bordered region it sits in (089's coloured blocks)."""
    import numpy as np
    from PIL import Image
    from scipy import ndimage

    arr = np.asarray(Image.open(DS / "files" / image).convert("RGB"))
    free = arr.max(axis=2) >= 150  # black rules are barriers
    labels, _ = ndimage.label(free)

    def label_at(cx: float, cy: float) -> int:
        # The text itself is black, so take the most common non-zero label
        # in a small window around the cell centre.
        x0, x1 = int(max(cx - 10, 0)), int(min(cx + 11, arr.shape[1]))
        y0, y1 = int(max(cy - 10, 0)), int(min(cy + 11, arr.shape[0]))
        window = labels[y0:y1, x0:x1]
        values, counts = np.unique(window[window > 0], return_counts=True)
        return int(values[counts.argmax()]) if len(values) else 0

    merged: list[dict] = []
    for cell in cells:
        cx = (xs[cell["c"]] + xs[cell["c"] + 1]) / 2
        cy = (ys[cell["r"]] + ys[cell["r"] + 1]) / 2
        label = label_at(cx, cy)
        if label == 0:
            merged.append(cell)
            continue
        yy, xx = np.where(labels == label)
        r0 = max(bisect_right(ys, int(yy.min())) - 1, 0)
        r1 = min(max(bisect_right(ys, int(yy.max())) - 1, 0), len(ys) - 2)
        c0 = max(bisect_right(xs, int(xx.min())) - 1, 0)
        c1 = min(max(bisect_right(xs, int(xx.max())) - 1, 0), len(xs) - 2)
        merged.append({
            "r": r0,
            "c": c0,
            "rowspan": r1 - r0 + 1,
            "colspan": c1 - c0 + 1,
            "value": cell["value"],
        })
    return merged


def build_grid(image: str, *, engine: RapidOcrEngine | None = None,
               merge: bool = False) -> dict:
    layout = LAYOUTS[image]
    path = DS / "files" / image
    engine = engine or RapidOcrEngine(num_threads=2)
    lines = engine.image_to_lines(_prepare_image(path, layout["scale"]))

    xs, ys = layout["x"], layout["y"]
    n_rows, n_cols = len(ys) - 1, len(xs) - 1
    scale = layout["scale"]
    buckets: dict[tuple[int, int], list[tuple[float, float, str]]] = defaultdict(list)
    for line in lines:
        cx = (line.box[0] + line.box[2]) / 2 / scale
        cy = (line.box[1] + line.box[3]) / 2 / scale
        c = min(max(bisect_right(xs, cx) - 1, 0), n_cols - 1)
        r = min(max(bisect_right(ys, cy) - 1, 0), n_rows - 1)
        buckets[(r, c)].append((cy, line.box[0], line.text.strip()))

    cells = []
    for (r, c), items in sorted(buckets.items()):
        items.sort()
        value = "\n".join(text for _, _, text in items if text)
        if value:
            cells.append({"r": r, "c": c, "value": value})

    if merge:
        if image == "010.png":
            cells = _merge_full_width_rows(
                cells, n_rows, n_cols, layout["header_rows"], layout["header_cols"]
            )
        else:
            cells = _merge_regions(image, cells, xs, ys)

    return {
        "table_id": Path(image).stem,
        "file": image,
        "n_rows": n_rows,
        "n_cols": n_cols,
        "header_rows": layout["header_rows"],
        "header_cols": layout["header_cols"],
        "cells": cells,
    }


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.split("\n", 1)[0])
    ap.add_argument("--image", choices=sorted(LAYOUTS), required=True)
    ap.add_argument("--out", default=str(OUT))
    ap.add_argument("--merge", action="store_true", help="recover merged cells")
    args = ap.parse_args()

    grid = build_grid(args.image, merge=args.merge)
    out_dir = Path(args.out)
    out_dir.mkdir(parents=True, exist_ok=True)
    suffix = ".merged" if args.merge else ""
    target = out_dir / f"{grid['table_id']}{suffix}.json"
    target.write_text(json.dumps(grid, ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"{grid['table_id']}: {grid['n_rows']}x{grid['n_cols']} "
          f"cells={len(grid['cells'])} -> {target}")


if __name__ == "__main__":
    main()
