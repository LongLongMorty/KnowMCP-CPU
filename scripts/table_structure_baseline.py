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


def build_grid(image: str, *, engine: RapidOcrEngine | None = None) -> dict:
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
    args = ap.parse_args()

    grid = build_grid(args.image)
    out_dir = Path(args.out)
    out_dir.mkdir(parents=True, exist_ok=True)
    target = out_dir / f"{grid['table_id']}.json"
    target.write_text(json.dumps(grid, ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"{grid['table_id']}: {grid['n_rows']}x{grid['n_cols']} "
          f"cells={len(grid['cells'])} -> {target}")


if __name__ == "__main__":
    main()
