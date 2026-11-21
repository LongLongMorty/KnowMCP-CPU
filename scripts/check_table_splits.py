#!/usr/bin/env python3
"""Check that pdf_table chunks keep tables intact across chunk boundaries.

Parses the pilot native PDFs in-process (no index, no embedding model) and,
for every pdf_table chunk, checks:

- header: the first Markdown line is the table's column header
  (metadata.table_header), so a continuation chunk keeps column meaning;
- columns: every data row has as many cells as the header (a row cut in the
  middle would have fewer);
- coverage: the parts of one split table cover its rows exactly once
  (metadata.table_rows ranges are contiguous, no gap, no overlap).

Usage: python scripts/check_table_splits.py [pdf ...]
"""
from __future__ import annotations

import json
import sys
from collections import defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from knowmcp.chunking.splitter import ChunkSplitter
from knowmcp.config import Settings
from knowmcp.parsers.document import DocumentParser
from knowmcp.parsers.pdf_table_words import split_markdown_row

DS = ROOT / "data/multimodal_table_recognition"


def pilot_files() -> list[Path]:
    with open(DS / "answers.pilot.jsonl", encoding="utf-8") as f:
        names = [q["file"] for q in map(json.loads, f) if q.get("source_type") == "native_pdf"]
    return [DS / "files" / n for n in dict.fromkeys(names)]


def main() -> int:
    sys.stdout.reconfigure(encoding="utf-8")
    files = [Path(p) for p in sys.argv[1:]] or pilot_files()
    s = Settings()
    parser = DocumentParser()  # native text layer only; table extraction needs no OCR
    splitter = ChunkSplitter(s.indexing.chunk_size, s.indexing.chunk_overlap)

    total = continuation = 0
    problems: list[str] = []
    ranges: dict[tuple, list[tuple[int, int]]] = defaultdict(list)
    for path in files:
        for chunk in splitter.split(parser.parse(path)):
            meta = chunk.metadata
            if meta.get("kind") != "pdf_table":
                continue
            total += 1
            where = f"{path.name} p{meta.get('page')} t{meta.get('table_index')} part={meta.get('part')}"
            if (meta.get("part") or 0) > 0:
                continuation += 1
            lines = [ln for ln in chunk.text.splitlines() if ln.strip().startswith("|")]
            header = (meta.get("table_header") or "").split("\n")[0]
            if header and (not lines or lines[0] != header):
                problems.append(f"header   {where}: first line {lines[0][:60] if lines else ''!r}")
            n_cols = len(split_markdown_row(header)) if header else None
            for row in lines[2:]:
                if n_cols is not None and len(split_markdown_row(row)) != n_cols:
                    problems.append(f"columns  {where}: {row[:60]!r}")
            if meta.get("table_rows"):
                start, end = meta["table_rows"]
                ranges[(path.name, meta.get("page"), meta.get("table_index"))].append((start, end))

    for key, spans in ranges.items():
        spans.sort()
        expected = 0
        for start, end in spans:
            if start != expected:
                problems.append(f"coverage {key}: rows {expected}..{start} missing or overlapping")
            expected = end

    print(f"Files                : {len(files)}")
    print(f"pdf_table chunks     : {total}")
    print(f"Continuation chunks  : {continuation} ({continuation * 100 / max(total, 1):.1f}%)")
    print(f"Split tables         : {len(ranges)}")
    print(f"Problems             : {len(problems)} ({len(problems) * 100 / max(total, 1):.1f}% of chunks)")
    for p in problems[:20]:
        print(f"  {p}")
    return 1 if problems else 0


if __name__ == "__main__":
    raise SystemExit(main())
