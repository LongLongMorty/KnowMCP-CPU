#!/usr/bin/env python3
"""A1 check: do answer values of native-PDF extract questions survive in table rows?

For every native_pdf extract question in answers.pilot.jsonl this compares two
representations of the same PDF:

- ``page``:  the plain ``get_text()`` page blocks (what was indexed before A1);
- ``table``: the word-based Markdown table blocks added by A1.

Metric per question:
- ``value_in``: every gold value appears in some block of that representation;
- ``same_row``: for 2+ values, all values sit on one line (one table row in the
  Markdown case, one text line in the page case).

Values are matched on number boundaries after dropping thousands separators, so
``39`` does not match inside ``39,281``.  This measures parsing only; it says
nothing about retrieval or answer accuracy.

    python scripts/eval_native_pdf_samerow.py
"""
from __future__ import annotations

import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from knowmcp.parsers.document import DocumentParser  # noqa: E402

DS = ROOT / "data/multimodal_table_recognition"


def _norm(text: str) -> str:
    return re.sub(r"(?<=\d)[,，](?=\d{3})", "", str(text)).replace(" ", "")


def _num_str(value) -> str:
    if isinstance(value, float):
        return f"{value:.2f}".rstrip("0").rstrip(".")
    return str(value)


def _contains(line: str, value: str) -> bool:
    value = _norm(value)
    if re.fullmatch(r"-?\d+(?:\.\d+)?", value):
        # number boundary; allow trailing zeros the source keeps (30650191.70)
        pattern = rf"(?<![\d.]){re.escape(value)}(?:0*)(?![\d])"
        return re.search(pattern, line) is not None
    return value in line


def gold_values(answer: dict) -> list[str]:
    if "items" in answer:
        return [_num_str(v) for v in answer["items"] if v not in (None, "")]
    if answer.get("value") not in (None, ""):
        return [_num_str(answer["value"])]
    return []


def score(lines: list[str], values: list[str]) -> tuple[bool, bool]:
    normed = [_norm(line) for line in lines]
    value_in = all(any(_contains(n, v) for n in normed) for v in values)
    same_row = len(values) < 2 or any(all(_contains(n, v) for v in values) for n in normed)
    return value_in, value_in and same_row


def main() -> int:
    sys.stdout.reconfigure(encoding="utf-8")
    pilot = [json.loads(x) for x in (DS / "answers.pilot.jsonl").open(encoding="utf-8")]
    cases = [q for q in pilot if q["source_type"] == "native_pdf"
             and q["question_type"] == "extract" and gold_values(q.get("answer") or {})]
    parser = DocumentParser()
    cache: dict[str, tuple[list[str], list[str]]] = {}
    totals = {"page": [0, 0], "table": [0, 0]}
    multi = 0
    for q in cases:
        if q["file"] not in cache:
            blocks = parser.parse(DS / "files" / q["file"])
            page = [ln for b in blocks if b.metadata["kind"] == "page" for ln in b.text.splitlines()]
            table = [ln for b in blocks if b.metadata["kind"] == "pdf_table" for ln in b.text.splitlines()]
            cache[q["file"]] = (page, table)
        page, table = cache[q["file"]]
        values = gold_values(q["answer"])
        multi += len(values) >= 2
        row = []
        for name, lines in (("page", page), ("table", table)):
            value_in, same = score(lines, values)
            totals[name][0] += value_in
            totals[name][1] += same
            row.append(f"{name}:{'in' if value_in else '--'}/{'row' if same else '---'}")
        print(f"{q['id']:3d} {q['file']:8s} n={len(values)} {'  '.join(row)}  {q['question'][:30]}")
    n = len(cases)
    print(f"\n{n} questions ({multi} with 2+ values)")
    for name, (value_in, same) in totals.items():
        print(f"  {name:5s}  values present {value_in}/{n}   same row {same}/{n}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
