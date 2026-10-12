"""Profile RapidOCR stages and compare tuning knobs on rendered PDF pages.

    python scripts/bench_ocr_knobs.py <file.pdf> [--pages 4] [--dpi 110]
"""

from __future__ import annotations

import argparse
import time
from concurrent.futures import ThreadPoolExecutor

import pymupdf
from rapidocr_onnxruntime import RapidOCR


def run(engine, pngs, workers=1):
    stages = [0.0, 0.0, 0.0]
    chars = 0

    def one(png):
        return engine(png)

    t = time.perf_counter()
    with ThreadPoolExecutor(max_workers=workers) as pool:
        for result, elapse in pool.map(one, pngs):
            if elapse:
                for k in range(3):
                    stages[k] += elapse[k]
            chars += sum(len(r[1]) for r in result or [])
    wall = time.perf_counter() - t
    n = len(pngs)
    return wall / n, [s / n for s in stages], chars / n


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("pdf")
    ap.add_argument("--pages", type=int, default=4)
    ap.add_argument("--dpi", type=int, default=110)
    args = ap.parse_args()

    doc = pymupdf.open(args.pdf)
    pngs = [doc[i].get_pixmap(dpi=args.dpi).tobytes("png") for i in range(args.pages)]

    variants = [
        ("default", {}, 1),
        ("no angle cls", {"use_angle_cls": False}, 1),
        ("no cls + rec_batch 16", {"use_angle_cls": False, "Rec.rec_batch_num": 16}, 1),
        ("no cls, 4 pages in parallel", {"use_angle_cls": False}, 4),
    ]
    for label, kwargs, workers in variants:
        try:
            engine = RapidOCR(**kwargs)
        except Exception as exc:  # noqa: BLE001
            print(f"{label:<30} unsupported kwargs: {exc}")
            continue
        engine(pngs[0])  # warmup
        per_page, stages, chars = run(engine, pngs, workers)
        print(
            f"{label:<30} {per_page:5.2f}s/page wall  "
            f"det {stages[0]:.2f} cls {stages[1]:.2f} rec {stages[2]:.2f}  chars/page {chars:.0f}"
        )


if __name__ == "__main__":
    main()
