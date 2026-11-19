#!/usr/bin/env python3
"""Measure whether table-level context survives chunking.

A financial table's unit ("In Thousands"), currency ("USD") and footnotes are
usually outside the cell grid.  After 480/166 chunking they often land in only
one chunk, so a later chunk's numbers lose their scale.

    python scripts/table_context_eval.py \
        --gold data/multimodal_table_recognition/context_gold/077.json

    # show what prepending a context header to every chunk would do
    python scripts/table_context_eval.py --gold ... --fix

The gold file:

    {
      "table_id": "077", "file": "077.pdf", "page": 1,
      "title": "CONSOLIDATED BALANCE SHEETS",
      "unit": "In Thousands", "currency": "USD",
      "currency_markers": ["USD"], "scale": 1000,
      "footnotes": [{"marker": "", "text": "See accompanying notes...", "target": "table"}]
    }

``currency_markers`` deliberately excludes "$": a dollar sign inside a cell is
local formatting, not a table-level currency declaration.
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

from knowmcp.chunking.splitter import ChunkSplitter  # noqa: E402
from knowmcp.config import Settings  # noqa: E402
from knowmcp.parsers.base import TextBlock  # noqa: E402

DEFAULT_DIR = ROOT / "data" / "multimodal_table_recognition"


def norm(text: str) -> str:
    # Remove all whitespace: PDF text layers break Chinese phrases across
    # lines ("坏账准备\n减少"), so a space-preserving comparison misses them.
    text = unicodedata.normalize("NFKC", str(text or ""))
    return re.sub(r"\s+", "", text).casefold()


def contains(text: str, needle: str) -> bool:
    return norm(needle) in norm(text)


def page_chunks(gold: dict, chunk_size: int, overlap: int) -> list[str]:
    path = DEFAULT_DIR / "files" / gold["file"]
    blocks = []
    if path.suffix.lower() in {".png", ".jpg", ".jpeg", ".webp"}:
        from knowmcp.ocr.rapidocr import RapidOcrEngine

        text = RapidOcrEngine(num_threads=2).image_to_text(path.read_bytes())
        blocks.append(TextBlock(text=text, metadata={"kind": "image"}))
    else:
        pages = gold.get("pages") or [gold.get("page", 1)]
        with pymupdf.open(path) as document:
            for page in pages:
                text = document[int(page) - 1].get_text("text")
                blocks.append(TextBlock(text=text, metadata={"kind": "page", "page": int(page)}))
    return [chunk.text for chunk in ChunkSplitter(chunk_size, overlap).split(blocks)]


def context_header(gold: dict) -> str:
    parts = [f"表：{gold.get('title', gold['table_id'])}"]
    if gold.get("unit"):
        parts.append(f"单位：{gold['unit']}")
    if gold.get("currency"):
        parts.append(f"币种：{gold['currency']}")
    if gold.get("column_units"):
        parts.append("列单位：" + "；".join(
            f"{column['column']}={column['unit']}" for column in gold["column_units"]
        ))
    for note in gold.get("footnotes") or []:
        parts.append(f"注：{note['text']}")
    return "[" + " | ".join(parts) + "]"


def attachment(chunks: list[str], gold: dict, header: str = "") -> dict:
    texts = [f"{header}\n{chunk}" if header else chunk for chunk in chunks]
    unit = [contains(text, gold["unit"]) for text in texts] if gold.get("unit") else [True] * len(texts)
    markers = gold.get("currency_markers") or ([gold["currency"]] if gold.get("currency") else [])
    currency = [
        any(contains(text, marker) for marker in markers) if markers else True
        for text in texts
    ]
    notes = gold.get("footnotes") or []
    footnote = [
        all(contains(text, note["text"]) for note in notes) if notes else True
        for text in texts
    ]
    columns = gold.get("column_units") or []
    column_hits = []
    for column in columns:
        markers = column.get("markers") or [column["unit"]]
        column_hits.append([any(contains(text, marker) for marker in markers) for text in texts])
    column_rates = {
        column["column"]: sum(hits) / max(len(texts), 1)
        for column, hits in zip(columns, column_hits, strict=False)
    }
    all_columns = (
        [all(hits[i] for hits in column_hits) for i in range(len(texts))]
        if column_hits else [True] * len(texts)
    )
    n = max(len(texts), 1)
    all_hit = [
        u and c and f and a
        for u, c, f, a in zip(unit, currency, footnote, all_columns, strict=False)
    ]
    return {
        "chunks": len(texts),
        "unit_rate": sum(unit) / n,
        "currency_rate": sum(currency) / n,
        "footnote_rate": sum(footnote) / n,
        "all_rate": sum(all_hit) / n,
        "table_level": all(all_hit) if all_hit else False,
        "column_rates": column_rates,
        "all_columns_rate": sum(all_columns) / n,
    }


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.split("\n", 1)[0])
    ap.add_argument("--gold", required=True)
    ap.add_argument("--fix", action="store_true", help="prepend a context header to every chunk")
    ap.add_argument("--json", action="store_true")
    args = ap.parse_args()

    gold = json.loads(Path(args.gold).read_text(encoding="utf-8"))
    settings = Settings()
    chunks = page_chunks(gold, settings.indexing.chunk_size, settings.indexing.chunk_overlap)
    header = context_header(gold)
    baseline = attachment(chunks, gold)
    fixed = attachment(chunks, gold, header) if args.fix else None

    result = {"table_id": gold["table_id"], "baseline": baseline, "fixed": fixed}
    if args.json:
        print(json.dumps(result, ensure_ascii=False, indent=1))
        return
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(errors="replace")

    def summary(metrics: dict) -> str:
        parts = []
        if gold.get("unit"):
            parts.append(f"unit={metrics['unit_rate']:.2f}")
        if gold.get("currency_markers") or gold.get("currency"):
            parts.append(f"currency={metrics['currency_rate']:.2f}")
        if gold.get("footnotes"):
            parts.append(f"footnote={metrics['footnote_rate']:.2f}")
        parts.append(f"all={metrics['all_rate']:.2f}")
        return " ".join(parts)

    print(f"table={gold['table_id']}  chunks={baseline['chunks']}")
    print(f"  baseline  {summary(baseline)}")
    if baseline["column_rates"]:
        print("  columns: " + " ".join(
            f"{name}={rate:.2f}" for name, rate in baseline["column_rates"].items()
        ))
    if fixed:
        print(f"  +header   {summary(fixed)}")
        print(f"  header: {header}")


if __name__ == "__main__":
    main()
