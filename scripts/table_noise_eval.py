#!/usr/bin/env python3
"""Measure OCR noise on hard table images.

Two cases:

- ``002.pdf``: scanned balance sheet with a red company seal over the header,
  handwritten signatures and a QR code.
- ``084.png``: UI screenshot with sort arrows, checkboxes and a clipped price
  column.

Metrics:

- ``value_recall``: gold numeric values found in the OCR text (commas ignored).
- ``value_exact_rate`` / ``value_near_rate``: gold values matched exactly or
  within two digit edits.
- ``mean_value_digit_cer``: per-value digit edit distance to the closest OCR
  token, averaged.  Extra digits from dates/IDs/page numbers are ignored.
- ``numeric_token_purity``: numeric tokens containing only digits/formatting
  characters (no CJK, letters or symbols).
- ``noise_token_rate``: tokens containing arrows/checkboxes/geometric shapes /
  replacement characters / PUA characters.
- ``header_noise``: noisy lines in the first 20% of lines.

    python scripts/table_noise_eval.py --gold data/.../noise_gold/002.json
    python scripts/table_noise_eval.py --gold data/.../noise_gold/084.json
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

import pymupdf  # noqa: E402

from knowmcp.ocr.rapidocr import RapidOcrEngine  # noqa: E402

DEFAULT_DIR = ROOT / "data" / "multimodal_table_recognition"
NUMERIC_TOKEN = re.compile(r"^[\d,.\-+%()$。]+$")
DATE_TOKEN = re.compile(r"(?:19|20)\d{2}|\d{1,2}[，,/]\d{4}")
DIGITS = re.compile(r"\d")


def is_noise_char(ch: str) -> bool:
    code = ord(ch)
    return (
        ch in "▲▼☑□■●◆★☆✓✔✗✘◀▶◁▷"
        or 0x2190 <= code <= 0x21FF  # arrows (⇩ ⇧ ⇅ ...)
        or 0x25A0 <= code <= 0x25FF  # geometric shapes
        or 0x2610 <= code <= 0x2612  # checkboxes
        or 0x2713 <= code <= 0x2718  # check marks
        or code == 0xFFFD
        or 0xE000 <= code <= 0xF8FF  # private use area
    )


def ocr_text(gold: dict) -> str:
    path = DEFAULT_DIR / "files" / gold["file"]
    engine = RapidOcrEngine(num_threads=2)
    if path.suffix.lower() == ".pdf":
        with pymupdf.open(path) as document:
            page = document[int(gold.get("page", 1)) - 1]
            png = page.get_pixmap(dpi=int(gold.get("dpi", 200))).tobytes("png")
        return engine.image_to_text(png)
    return engine.image_to_text(path.read_bytes())


def digits(text: str) -> str:
    return "".join(DIGITS.findall(str(text or "")))


def levenshtein(a: str, b: str) -> int:
    if len(a) < len(b):
        a, b = b, a
    previous = list(range(len(b) + 1))
    for i, ca in enumerate(a, 1):
        current = [i]
        for j, cb in enumerate(b, 1):
            current.append(min(
                previous[j] + 1,
                current[j - 1] + 1,
                previous[j - 1] + (ca != cb),
            ))
        previous = current
    return previous[-1]


def evaluate(gold: dict, text: str) -> dict:
    gold_values = [str(value) for value in gold.get("values", [])]
    tokens = [token for token in re.split(r"\s+", text) if token]
    flat = digits(text)
    found = sum(1 for value in gold_values if digits(value) and digits(value) in flat)

    # Per-value digit error against the closest OCR token.  This ignores the
    # extra digits (dates, IDs, page numbers) that make a global CER useless.
    ocr_digits = [digits(token) for token in tokens if digits(token)]
    distances = []
    exact = near = 0
    for value in gold_values:
        wanted = digits(value)
        if not wanted:
            continue
        best = min((levenshtein(wanted, candidate) for candidate in ocr_digits),
                   default=len(wanted))
        distances.append(best / len(wanted))
        exact += best == 0
        near += best <= 2
    total = max(len(distances), 1)

    numeric = [
        token for token in tokens
        if len(digits(token)) >= 3 and not DATE_TOKEN.search(token)
    ]
    pure = [token for token in numeric if NUMERIC_TOKEN.match(token)]
    noise = [token for token in tokens if any(is_noise_char(ch) for ch in token)]

    lines = [line for line in text.splitlines() if line.strip()]
    header_count = max(1, len(lines) // 5)
    header_noise = sum(
        1 for line in lines[:header_count] if any(is_noise_char(ch) for ch in line)
    )

    return {
        "table_id": gold["table_id"],
        "values_total": len(gold_values),
        "values_found": found,
        "value_recall": found / max(len(gold_values), 1),
        "value_exact_rate": exact / total,
        "value_near_rate": near / total,
        "mean_value_digit_cer": sum(distances) / total,
        "tokens": len(tokens),
        "numeric_tokens": len(numeric),
        "numeric_token_purity": len(pure) / max(len(numeric), 1),
        "noise_tokens": len(noise),
        "noise_token_rate": len(noise) / max(len(tokens), 1),
        "header_noise": header_noise,
    }


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.split("\n", 1)[0])
    ap.add_argument("--gold", required=True)
    ap.add_argument("--json", action="store_true")
    args = ap.parse_args()

    gold = json.loads(Path(args.gold).read_text(encoding="utf-8"))
    result = evaluate(gold, ocr_text(gold))
    if args.json:
        print(json.dumps(result, ensure_ascii=False, indent=1))
        return
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(errors="replace")
    print(f"table={result['table_id']}")
    print(f"  values      {result['values_found']}/{result['values_total']} "
          f"recall={result['value_recall']:.3f} "
          f"exact={result['value_exact_rate']:.3f} "
          f"near={result['value_near_rate']:.3f}")
    print(f"  value CER   {result['mean_value_digit_cer']:.4f}")
    print(f"  purity      {result['numeric_token_purity']:.3f} "
          f"({result['numeric_tokens']} numeric tokens)")
    print(f"  noise       {result['noise_tokens']}/{result['tokens']} "
          f"rate={result['noise_token_rate']:.3f} header_noise={result['header_noise']}")


if __name__ == "__main__":
    main()
