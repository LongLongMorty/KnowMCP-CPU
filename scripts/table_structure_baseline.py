#!/usr/bin/env python3
"""Baseline table-structure parser for the two pilot images.

OCR lines are fed to :func:`knowmcp.ocr.grid.parse_grid`, which recovers the
grid from shaded cells (089), rule lines (bordered tables) or OCR-box
clustering (010's cards).  No hard-coded row/column boundaries.

    python scripts/table_structure_baseline.py --image 010.png
    python scripts/table_structure_baseline.py --image 089.png --merge
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from knowmcp.ocr.grid import parse_grid  # noqa: E402
from knowmcp.ocr.rapidocr import RapidOcrEngine  # noqa: E402

DS = ROOT / "data" / "multimodal_table_recognition"
OUT = DS / "structure_pred"

# OCR runs on an upscaled copy for the small synthetic grid.
SCALES = {
    "010.png": 1,
    "020.png": 1,
    "024.png": 2,
    "026.png": 2,
    "028.jpg": 1,
    "089.png": 3,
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


def build_grid(image: str, *, engine: RapidOcrEngine | None = None,
               merge: bool = False, scale: int | None = None,
               profile: str = "general") -> dict:
    path = DS / "files" / image
    scale = scale if scale is not None else SCALES.get(image, 1)
    engine = engine or RapidOcrEngine(num_threads=2)
    lines = engine.image_to_lines(_prepare_image(path, scale))
    grid = parse_grid(lines, image_path=path, scale=scale, merge=merge, profile=profile)
    if grid is None:
        return {
            "table_id": Path(image).stem,
            "file": image,
            "n_rows": 0,
            "n_cols": 0,
            "header_rows": 0,
            "header_cols": 0,
            "cells": [],
        }
    return grid.to_dict(Path(image).stem, image)


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.split("\n", 1)[0])
    ap.add_argument("--image", choices=sorted(SCALES), required=True)
    ap.add_argument("--out", default=str(OUT))
    ap.add_argument("--merge", action="store_true", help="recover merged cells")
    ap.add_argument("--profile", choices=["general", "budget", "schedule"],
                    default="general",
                    help="table-specific heuristics (default: general)")
    args = ap.parse_args()

    grid = build_grid(args.image, merge=args.merge, profile=args.profile)
    out_dir = Path(args.out)
    out_dir.mkdir(parents=True, exist_ok=True)
    suffix = ".merged" if args.merge else ""
    target = out_dir / f"{grid['table_id']}{suffix}.json"
    target.write_text(json.dumps(grid, ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"{grid['table_id']}: {grid['n_rows']}x{grid['n_cols']} "
          f"cells={len(grid['cells'])} -> {target}")


if __name__ == "__main__":
    main()
