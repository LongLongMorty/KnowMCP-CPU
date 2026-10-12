"""OCR accuracy vs speed per DPI, scored against the PDF's own text layer.

Only meaningful for PDFs that *have* a text layer (it is the ground truth).

    python scripts/bench_ocr_accuracy.py <file.pdf> [--pages 4] [--dpi 150,110,90,72]
"""

from __future__ import annotations

import argparse
import difflib
import re
import time

import pymupdf
from rapidocr_onnxruntime import RapidOCR

_WS = re.compile(r"\s+")


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("pdf")
    ap.add_argument("--pages", type=int, default=4)
    ap.add_argument("--dpi", default="150,110,90,72")
    args = ap.parse_args()

    doc = pymupdf.open(args.pdf)
    pages = range(min(args.pages, len(doc)))
    truth = [_WS.sub("", doc[i].get_text()) for i in pages]
    engine = RapidOCR(use_angle_cls=False)
    engine(doc[0].get_pixmap(dpi=72).tobytes("png"))

    for dpi in (int(d) for d in args.dpi.split(",")):
        secs, scores = 0.0, []
        for i in pages:
            png = doc[i].get_pixmap(dpi=dpi).tobytes("png")
            t = time.perf_counter()
            result, _ = engine(png)
            secs += time.perf_counter() - t
            text = _WS.sub("", "".join(r[1] for r in result or []))
            scores.append(difflib.SequenceMatcher(None, truth[i], text, autojunk=False).ratio())
        print(
            f"dpi={dpi:>3}: {secs / len(pages):5.2f}s/page  "
            f"similarity to text layer {sum(scores) / len(scores):.3f} "
            f"{[round(s, 3) for s in scores]}"
        )


if __name__ == "__main__":
    main()
