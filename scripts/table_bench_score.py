#!/usr/bin/env python3
"""Score predictions against the multimodal table benchmark answer key.

    python scripts/table_bench_score.py \
        --gold data/multimodal_table_recognition/answers.pilot.jsonl \
        --pred data/multimodal_table_recognition/predictions.jsonl

A prediction only needs ``id`` plus either an ``answer`` object (same shape as
the gold file) or a bare ``value`` / ``items`` / string / number.

Comparison rules
----------------
number       parsed, unit-scaled when both sides name a unit, then compared
             with an absolute tolerance (default 0.01) or a relative one.
string       NFKC, full-width dash -> "-", whitespace removed, case-folded.
json_array   element-wise, order-sensitive by default (``--unordered`` to relax).
json         structure: cell-level F1 over header rows + data rows.
unanswerable correct only when the prediction is null / "" / "NOT_FOUND".

Exit code is 0 when every gold answer is present, 1 when records are missing.
"""

from __future__ import annotations

import argparse
import json
import math
import re
import sys
import unicodedata
from collections import Counter, defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_GOLD = ROOT / "data" / "multimodal_table_recognition" / "answers.pilot.jsonl"

UNIT_SCALE = {
    "元": 1.0,
    "千元": 1e3,
    "万元": 1e4,
    "亿元": 1e8,
    "美元": 1.0,
    "千美元": 1e3,
    "万美元": 1e4,
    "$": 1.0,
    "$'000": 1e3,
    "千美元(usd)": 1e3,
}
PERCENT_UNITS = {"%", "百分比"}
NUMBER_RE = re.compile(r"^[+-]?(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?$")


def norm_text(value) -> str:
    text = unicodedata.normalize("NFKC", str(value if value is not None else ""))
    text = text.replace("－", "-").replace("—", "-").replace("–", "-")
    text = re.sub(r"\s+", "", text)
    return text.casefold()


def parse_number(value):
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return float(value)
    text = unicodedata.normalize("NFKC", str(value or "")).strip()
    if not text:
        return None
    negative = text.startswith("(") and text.endswith(")")
    if negative:
        text = text[1:-1]
    text = text.replace(",", "").replace("，", "").replace("$", "").replace("￥", "")
    text = text.replace("%", "").strip()
    if text in {"-", "—", "–", "/", "N/A", "n/a"}:
        return 0.0 if text in {"-", "—", "–"} else None
    if not NUMBER_RE.match(text):
        return None
    number = float(text)
    return -number if negative else number


def scale_of(unit) -> float:
    if not unit:
        return 1.0
    return UNIT_SCALE.get(str(unit).strip().casefold(), 1.0)


def unwrap(answer, key, default=None):
    """Accept both the gold shape {"value": x} and a bare x."""
    if isinstance(answer, dict):
        return answer.get(key, default)
    return answer if key == "value" else default


def compare_number(gold, pred, abs_tol: float, rel_tol: float) -> bool:
    g = unwrap(gold, "value")
    p = unwrap(pred, "value")
    gv, pv = parse_number(g), parse_number(p)
    if gv is None or pv is None:
        return False
    if isinstance(gold, dict) and isinstance(pred, dict):
        gu, pu = gold.get("unit"), pred.get("unit")
        if gu and pu and str(gu) != str(pu):
            pv = pv * scale_of(pu) / scale_of(gu)
    if gv == pv:
        return True
    return abs(gv - pv) <= max(abs_tol, rel_tol * max(abs(gv), abs(pv), 1e-9))


def compare_string(gold, pred) -> bool:
    g = unwrap(gold, "value")
    p = unwrap(pred, "value")
    if g is None or p is None:
        return False
    return norm_text(g) == norm_text(p)


def _items(answer):
    if isinstance(answer, dict):
        return answer.get("items")
    if isinstance(answer, list):
        return answer
    return None


def compare_array(gold, pred, *, unordered: bool, abs_tol: float, rel_tol: float) -> bool:
    g, p = _items(gold), _items(pred)
    if g is None or p is None or len(g) != len(p):
        return False
    if unordered:
        g = sorted(g, key=lambda x: norm_text(x))
        p = sorted(p, key=lambda x: norm_text(x))
    for gv, pv in zip(g, p, strict=False):
        if gv is None or pv is None:
            if gv is not None or pv is not None:
                return False
            continue
        gn, pn = parse_number(gv), parse_number(pv)
        if gn is not None and pn is not None:
            if not math.isclose(gn, pn, abs_tol=max(abs_tol, rel_tol * max(abs(gn), abs(pn), 1e-9))):
                return False
        elif norm_text(gv) != norm_text(pv):
            return False
    return True


def structure_cells(answer) -> tuple[list[str], list[str]]:
    """(header cells, data cells) flattened."""
    if not isinstance(answer, dict):
        return [], []
    header = [cell for row in (answer.get("header_rows") or []) for cell in (row or [])]
    rows = [cell for row in (answer.get("rows") or []) for cell in (row or [])]
    return [norm_text(c) for c in header], [norm_text(c) for c in rows]


def compare_structure(gold, pred, abs_tol: float, rel_tol: float) -> tuple[bool, float]:
    gh, gr = structure_cells(gold)
    ph, pr = structure_cells(pred)
    gold_cells, pred_cells = gh + gr, ph + pr
    if not gold_cells and not pred_cells:
        return True, 1.0
    # cell-level F1 with multiplicity
    gold_count, pred_count = Counter(gold_cells), Counter(pred_cells)
    overlap = sum((gold_count & pred_count).values())
    precision = overlap / len(pred_cells) if pred_cells else 0.0
    recall = overlap / len(gold_cells) if gold_cells else 0.0
    f1 = 2 * precision * recall / (precision + recall) if precision + recall else 0.0
    return f1 >= 0.999, f1


def score_one(gold: dict, pred, *, unordered: bool, abs_tol: float, rel_tol: float):
    answerable = gold.get("answerable", True)
    fmt = gold.get("answer_format")
    gold_answer = gold.get("answer")

    if not answerable:
        pv = unwrap(pred, "value") if isinstance(pred, dict) else pred
        ok = pv is None or norm_text(pv) in {"", "notfound", "null", "none", "无法作答"}
        return ok, 1.0 if ok else 0.0

    if pred is None:
        return False, 0.0
    if fmt == "number":
        ok = compare_number(gold_answer, pred, abs_tol, rel_tol)
        return ok, 1.0 if ok else 0.0
    if fmt == "string":
        ok = compare_string(gold_answer, pred)
        return ok, 1.0 if ok else 0.0
    if fmt == "json_array":
        ok = compare_array(gold_answer, pred, unordered=unordered,
                           abs_tol=abs_tol, rel_tol=rel_tol)
        return ok, 1.0 if ok else 0.0
    if fmt == "json":
        return compare_structure(gold_answer, pred, abs_tol, rel_tol)
    return False, 0.0


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.split("\n", 1)[0])
    ap.add_argument("--gold", default=str(DEFAULT_GOLD))
    ap.add_argument("--pred", required=True)
    ap.add_argument("--abs-tol", type=float, default=0.01)
    # Financial tables are reported to the cent; a relative tolerance on a
    # 19-million figure would silently accept a 19-unit error.
    ap.add_argument("--rel-tol", type=float, default=0.0)
    ap.add_argument("--unordered", action="store_true", help="json_array order-insensitive")
    ap.add_argument("--show-errors", type=int, default=10)
    ap.add_argument("--json", action="store_true", help="emit machine-readable summary")
    args = ap.parse_args()

    gold = [json.loads(line) for line in Path(args.gold).read_text(encoding="utf-8").splitlines() if line.strip()]
    preds = {}
    for line in Path(args.pred).read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        record = json.loads(line)
        preds[record["id"]] = record.get("answer", record.get("prediction"))

    buckets: dict[str, list[float]] = defaultdict(list)
    errors = []
    missing = []
    for record in gold:
        if record["id"] not in preds:
            missing.append(record["id"])
            continue
        ok, f1 = score_one(record, preds[record["id"]], unordered=args.unordered,
                           abs_tol=args.abs_tol, rel_tol=args.rel_tol)
        buckets["all"].append(f1)
        buckets[f"type:{record['question_type']}"].append(f1)
        buckets[f"format:{record['answer_format']}"].append(f1)
        buckets[f"source:{record['source_type']}"].append(f1)
        buckets[f"confidence:{record['confidence']}"].append(f1)
        if not ok:
            errors.append(record["id"])

    summary = {
        "gold": len(gold),
        "predicted": len(preds),
        "missing": missing,
        "accuracy": {
            key: round(sum(values) / len(values), 4)
            for key, values in sorted(buckets.items())
        },
        "counts": {key: len(values) for key, values in sorted(buckets.items())},
        "errors": errors,
    }

    if args.json:
        print(json.dumps(summary, ensure_ascii=False, indent=1))
    else:
        print(f"gold={summary['gold']} predicted={summary['predicted']} missing={len(missing)}")
        for key in ("all", "type:extract", "type:thinking", "type:structure",
                    "source:native_pdf", "source:scanned_pdf", "source:image"):
            if key in summary["accuracy"]:
                print(f"  {key:24s} {summary['accuracy'][key]:.3f}  (n={summary['counts'][key]})")
        print(f"  errors: {len(errors)}")
        for qid in errors[: args.show_errors]:
            record = next(r for r in gold if r["id"] == qid)
            print(f"    id={qid} [{record['question_type']}/{record['answer_format']}] "
                  f"{record['question']} | pred={preds.get(qid)!r}")
    if missing:
        sys.exit(1)


if __name__ == "__main__":
    main()
