#!/usr/bin/env python3
"""Prototype: rebuild table rows from PyMuPDF word coordinates (no new deps).

Checks the 30 reviewed core facts in scripts/eval_tables_lenovo_review.json:
does the expected metric label and value land in the same reconstructed row?
Extraction uses geometry only; expected metric/value are used for scoring.
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

import pymupdf

ROOT = Path(__file__).resolve().parents[1]
STRIP = str.maketrans("", "", "() 　,")


def norm(text: str) -> str:
    return text.translate(STRIP).replace("美仙", "")


def build_rows(page, y_tol: float):
    """Cluster words into rows by vertical centre (tolerance in points)."""
    words = sorted(page.get_text("words"), key=lambda w: (w[1] + w[3]) / 2)
    rows: list[dict] = []
    for x0, y0, _, y1, text, *_ in words:
        yc = (y0 + y1) / 2
        if rows and yc - rows[-1]["y"] <= y_tol:
            row = rows[-1]
            row["words"].append((x0, text))
            row["y"] = (row["y"] * (len(row["words"]) - 1) + yc) / len(row["words"])
        else:
            rows.append({"y": yc, "words": [(x0, text)]})
    for row in rows:
        row["words"].sort()
        row["text"] = " ".join(t for _, t in row["words"])
    return rows


def check(rows, metric: str, value: str):
    want = norm(value)
    for row in rows:
        values = {norm(t) for _, t in row["words"]}
        if want in values and metric in row["text"].replace(" ", ""):
            return row
    return None


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--tol", type=float, default=3.0)
    ap.add_argument("--verbose", action="store_true")
    args = ap.parse_args()
    sys.stdout.reconfigure(encoding="utf-8")
    cases = json.loads((ROOT / "scripts/eval_tables_lenovo_review.json").read_text(encoding="utf-8"))
    docs, cache, ok = {}, {}, 0
    for case in cases:
        doc = docs.setdefault(case["file"], pymupdf.open(ROOT / "lenovo" / case["file"]))
        key = (case["file"], case["page"])
        if key not in cache:
            cache[key] = build_rows(doc[case["page"] - 1], args.tol)
        row = check(cache[key], case["expected_metric"], case["value_raw"])
        ok += row is not None
        if row is None or args.verbose:
            mark = "OK  " if row else "MISS"
            print(mark, case["case_id"], case["expected_metric"], case["value_raw"],
                  "|", row["text"][:80] if row else "")
    total_assets = [c for c in cases if c["expected_metric"] == "總資產"]
    ta_ok = sum(
        check(cache[(c["file"], c["page"])], c["expected_metric"], c["value_raw"]) is not None
        for c in total_assets
    )
    print(f"tol={args.tol}: core same-row {ok}/{len(cases)}, total-assets {ta_ok}/{len(total_assets)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
