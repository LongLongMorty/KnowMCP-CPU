"""Time RapidOCR on rendered PDF pages at several DPIs.

    python scripts/bench_ocr.py <file.pdf> [--pages 5] [--dpi 150,110,90]
"""

from __future__ import annotations

import argparse
import time

import pymupdf
from rapidocr_onnxruntime import RapidOCR


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("pdf")
    ap.add_argument("--pages", type=int, default=5)
    ap.add_argument("--dpi", default="150,110,90")
    args = ap.parse_args()

    engine = RapidOCR()
    doc = pymupdf.open(args.pdf)
    pages = list(range(min(args.pages, len(doc))))
    text_chars = [len(doc[i].get_text().strip()) for i in pages]
    print(f"{args.pdf}: {len(doc)} pages, text-layer chars on sampled pages: {text_chars}")

    t = time.perf_counter()
    engine(doc[0].get_pixmap(dpi=72).tobytes("png"))  # warm up / model load
    print(f"model load + warmup: {time.perf_counter() - t:.1f}s")

    for dpi in (int(d) for d in args.dpi.split(",")):
        times, chars = [], []
        for i in pages:
            png = doc[i].get_pixmap(dpi=dpi).tobytes("png")
            t = time.perf_counter()
            result, _ = engine(png)
            times.append(time.perf_counter() - t)
            chars.append(sum(len(r[1]) for r in result or []))
        print(
            f"dpi={dpi:>3}: {sum(times) / len(times):5.2f}s/page "
            f"(min {min(times):.2f}, max {max(times):.2f})  ocr chars/page {chars}"
        )


if __name__ == "__main__":
    main()
