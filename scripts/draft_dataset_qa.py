#!/usr/bin/env python3
"""Draft QA annotations for the collected OCR dataset (for human review).

Reads ``1_table_screenshots/qa_benchmark.jsonl`` and
``4_two_column_narrative/qa_benchmark.jsonl``, uses the source PDFs to propose a
question / answer / metric / period, and writes ``*.draft.jsonl`` next to each
file (the originals are never overwritten). Every draft is marked
``draft=true, needs_review=true``; headers and periods in financial tables are
often messy, so treat the output as a starting point, not ground truth.

    python scripts/draft_dataset_qa.py
"""
from __future__ import annotations

import argparse
import json
import re
from pathlib import Path

import pymupdf

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_DS = ROOT / "data" / "eval" / "ocr_eval_dataset"

NUMERIC = re.compile(r"^-?[\d,]+(?:\.\d+)?%?$")


def _find_pdf(raw_dirs: list[Path], name: str) -> Path | None:
    for root in raw_dirs:
        if not root.exists():
            continue
        for path in root.rglob(name):
            return path
        for path in root.rglob("*.pdf"):
            if path.name == name:
                return path
    return None


def _cell(value) -> str:
    return re.sub(r"\s+", " ", str(value or "")).strip()


def _draft_table(pdf: Path, page_num: int) -> dict | None:
    try:
        doc = pymupdf.open(pdf)
        page = doc[page_num - 1]
        tables = page.find_tables().tables
    except Exception:  # noqa: BLE001
        return None
    best = None
    best_area = 0
    for table in tables:
        try:
            grid = [[_cell(c) for c in row] for row in table.extract()]
        except Exception:  # noqa: BLE001
            continue
        if not grid or len(grid) < 3:
            continue
        area = len(grid) * max((len(row) for row in grid), default=0)
        if area > best_area:
            best, best_area = (grid, table), area
    if best is None:
        return None
    grid, table = best
    header = [h for h in (getattr(table.header, "names", None) or grid[0])]
    for row in grid[1:]:
        label = next((c for c in row if c and not NUMERIC.match(c)), "")
        for col, value in enumerate(row):
            if not NUMERIC.match(value):
                continue
            period = header[col] if col < len(header) and header[col] else "[待核对]"
            return {
                "question": f"{label or '[待核对指标]'}在「{period}」下是多少？",
                "answer_text": value,
                "metric": label or "[待核对]",
                "period": period,
                "unit": "[待核对]",
                "draft": True,
                "needs_review": True,
            }
    return None


def _draft_narrative(merged_pdf: Path, page_num: int) -> dict | None:
    try:
        doc = pymupdf.open(merged_pdf)
        page = doc[page_num - 1]
        blocks = [b[4].strip() for b in page.get_text("blocks") if len(b[4].strip()) >= 40]
    except Exception:  # noqa: BLE001
        return None
    if not blocks:
        return None
    answer = re.sub(r"\s+", " ", blocks[0])
    topic = re.split(r"[。；;，,]", answer)[0][:24]
    return {
        "question": f"本页关于「{topic}」的说明是什么？",
        "answer_text": answer[:200],
        "draft": True,
        "needs_review": True,
    }


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.split("\n", 1)[0])
    ap.add_argument("--dataset", default=str(DEFAULT_DS))
    args = ap.parse_args()
    ds = Path(args.dataset)
    raw_dirs = [ds / "_raw_pdfs", ROOT / "lenovo"]

    cat1 = ds / "1_table_screenshots" / "qa_benchmark.jsonl"
    if cat1.exists():
        records = [json.loads(line) for line in cat1.read_text(encoding="utf-8").splitlines() if line]
        filled = 0
        for rec in records:
            pdf = _find_pdf(raw_dirs, rec.get("source_pdf", ""))
            if pdf is None:
                continue
            draft = _draft_table(pdf, int(rec.get("page_num", 1)))
            if draft:
                rec["qa_pairs"] = [draft]
                filled += 1
        out = cat1.with_name("qa_benchmark.draft.jsonl")
        out.write_text("\n".join(json.dumps(r, ensure_ascii=False) for r in records), encoding="utf-8")
        print(f"[cat1] drafted {filled}/{len(records)} -> {out}")
        for rec in records[:3]:
            qa = (rec.get("qa_pairs") or [{}])[0]
            print(f"  {rec['sample_id']}: {qa.get('question')} => {qa.get('answer_text')}")

    cat4 = ds / "4_two_column_narrative" / "qa_benchmark.jsonl"
    merged = ds / "4_two_column_narrative" / "two_column_narrative_set.pdf"
    if cat4.exists() and merged.exists():
        records = [json.loads(line) for line in cat4.read_text(encoding="utf-8").splitlines() if line]
        filled = 0
        for rec in records:
            draft = _draft_narrative(merged, int(rec.get("merged_pdf_page", 1)))
            if draft:
                rec.update(draft)
                filled += 1
        out = cat4.with_name("qa_benchmark.draft.jsonl")
        out.write_text("\n".join(json.dumps(r, ensure_ascii=False) for r in records), encoding="utf-8")
        print(f"[cat4] drafted {filled}/{len(records)} -> {out}")
        for rec in records[:3]:
            print(f"  {rec['sample_id']}: {rec.get('question')}")


if __name__ == "__main__":
    main()
