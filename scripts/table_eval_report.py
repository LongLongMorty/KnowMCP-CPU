#!/usr/bin/env python3
"""One report for all table-evaluation suites.

Runs the five suites against the local dataset and prints per-table results:

    structure     Cell Triplet F1 (010, 089)
    context       chunk-level unit/currency/footnote attachment (077, 006, 084)
    continuation  cross-page table identity/row continuity (009)
    noise         value accuracy and UI-noise intrusion (002, 084)
    row_units     time-range durations (010)

    python scripts/table_eval_report.py
    python scripts/table_eval_report.py --only structure,row_units
    python scripts/table_eval_report.py --json

The gold and prediction JSON files live under
``data/multimodal_table_recognition`` (gitignored); missing files are reported
as skipped, not fatal.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "scripts"))

from table_context_eval import attachment, context_header, page_chunks  # noqa: E402
from table_continuation_eval import baseline as continuation_baseline  # noqa: E402
from table_continuation_eval import fixed as continuation_fixed  # noqa: E402
from table_continuation_eval import parse_pages  # noqa: E402
from table_noise_eval import evaluate as noise_evaluate  # noqa: E402
from table_noise_eval import ocr_text  # noqa: E402
from table_row_units_eval import evaluate as row_units_evaluate  # noqa: E402
from table_structure_eval import Grid  # noqa: E402
from table_structure_eval import evaluate as structure_evaluate  # noqa: E402

from knowmcp.config import Settings  # noqa: E402

DEFAULT_DATASET = ROOT / "data" / "multimodal_table_recognition"
SUITES = ("structure", "context", "continuation", "noise", "row_units")


def _load(path: Path):
    return json.loads(path.read_text(encoding="utf-8")) if path.exists() else None


def run_structure(dataset: Path, missing: list[str]) -> dict:
    result = {}
    for table in ("010", "089", "020", "028"):
        gold_path = dataset / "structure_gold" / f"{table}.json"
        pred_path = dataset / "structure_pred" / f"{table}.merged.json"
        gold, pred = _load(gold_path), _load(pred_path)
        if gold is None or pred is None:
            missing.append(f"structure:{table}")
            continue
        metrics = structure_evaluate(
            Grid.load(gold_path), Grid.load(pred_path)
        )
        metrics["profile"] = pred.get("profile", "general")
        result[table] = metrics
    return result


def run_context(dataset: Path, settings: Settings, missing: list[str]) -> dict:
    result = {}
    for table in ("077", "006", "084"):
        gold_path = dataset / "context_gold" / f"{table}.json"
        gold = _load(gold_path)
        if gold is None:
            missing.append(f"context:{table}")
            continue
        chunks = page_chunks(
            gold, settings.indexing.chunk_size, settings.indexing.chunk_overlap
        )
        header = context_header(gold)
        result[table] = {
            "fields": {
                "unit": bool(gold.get("unit")),
                "currency": bool(gold.get("currency_markers") or gold.get("currency")),
                "footnote": bool(gold.get("footnotes")),
                "columns": bool(gold.get("column_units")),
            },
            "baseline": attachment(chunks, gold),
            "fixed": attachment(chunks, gold, header),
        }
    return result


def run_continuation(dataset: Path, missing: list[str]) -> dict:
    gold = _load(dataset / "continuation_gold" / "009.json")
    if gold is None:
        missing.append("continuation:009")
        return {}
    grids = parse_pages(gold["file"], gold["pages"])
    return {
        "009": {
            "pages": len(gold["pages"]),
            "baseline": continuation_baseline(grids, gold["header"]),
            "fixed": continuation_fixed(grids, gold["header"]),
        }
    }


def run_noise(dataset: Path, missing: list[str]) -> dict:
    result = {}
    for table in ("002", "084"):
        gold = _load(dataset / "noise_gold" / f"{table}.json")
        if gold is None:
            missing.append(f"noise:{table}")
            continue
        result[table] = noise_evaluate(gold, ocr_text(gold))
    return result


def run_row_units(dataset: Path, missing: list[str]) -> dict:
    gold = _load(dataset / "structure_gold" / "010.json")
    pred_path = dataset / "structure_pred" / "010.merged.json"
    if gold is None or not pred_path.exists():
        missing.append("row_units:010")
        return {}
    return {"010": row_units_evaluate(gold, Grid.load(pred_path))}


def _rate(value) -> str:
    return f"{value:.3f}" if isinstance(value, (int, float)) else "-"


def _pair(base, fixed, key: str) -> str:
    return f"{_rate(base.get(key))}/{_rate(fixed.get(key))}"


def print_structure(data: dict) -> None:
    print("\n[structure] Cell Triplet F1")
    print("table  profile   strict P  strict R  strict F1  soft F1  cell F1")
    for table, metrics in data.items():
        strict = metrics["triplet_strict"]
        soft = metrics["triplet_soft"]
        print(f"{table:5s}  {metrics.get('profile', 'general'):8s}  "
              f"{strict['precision']:8.3f}  {strict['recall']:8.3f}  "
              f"{strict['f1']:9.3f}  {soft['f1']:7.3f}  {metrics['cell']['f1']:7.3f}")


def print_context(data: dict) -> None:
    print("\n[context] chunk-level attachment (baseline/fixed)")
    print("table  chunks  unit          currency      footnote      columns       all")
    for table, pair in data.items():
        base, fixed, fields = pair["baseline"], pair["fixed"], pair["fields"]
        unit = _pair(base, fixed, "unit_rate") if fields["unit"] else "-"
        currency = _pair(base, fixed, "currency_rate") if fields["currency"] else "-"
        footnote = _pair(base, fixed, "footnote_rate") if fields["footnote"] else "-"
        columns = _pair(base, fixed, "all_columns_rate") if fields["columns"] else "-"
        print(f"{table:5s}  {base['chunks']:6d}  {unit:12s}  {currency:12s}  "
              f"{footnote:12s}  {columns:12s}  {_pair(base, fixed, 'all_rate')}")


def print_continuation(data: dict) -> None:
    print("\n[continuation] cross-page table")
    print("table  pages  tables(base/fixed)  section_fill(base/fixed)  row_continuity(fixed)")
    for table, pair in data.items():
        base, fixed = pair["baseline"], pair["fixed"]
        print(f"{table:5s}  {pair['pages']:5d}  {base['tables']:>6d}/{fixed['tables']:<6d}  "
              f"{base['section_fill_rate']:.3f}/{fixed['section_fill_rate']:.3f}          "
              f"{fixed['row_index_continuity']}")


def print_noise(data: dict) -> None:
    print("\n[noise] OCR values and UI noise")
    print("table  values   exact  mean CER  purity  noise tokens  header noise")
    for table, metrics in data.items():
        print(f"{table:5s}  {metrics['values_found']:>2d}/{metrics['values_total']:<3d}  "
              f"{metrics['value_exact_rate']:.3f}  {metrics['mean_value_digit_cer']:.4f}    "
              f"{metrics['numeric_token_purity']:.3f}   "
              f"{metrics['noise_tokens']:>3d}/{metrics['tokens']:<4d}  {metrics['header_noise']}")


def print_row_units(data: dict) -> None:
    print("\n[row_units] time-range durations")
    print("table  rows  baseline  annotated")
    for table, metrics in data.items():
        print(f"{table:5s}  {metrics['rows']:4d}  {metrics['baseline_rate']:.3f}     "
              f"{metrics['annotated_rate']:.3f}")


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.split("\n", 1)[0])
    ap.add_argument("--dataset", default=str(DEFAULT_DATASET))
    ap.add_argument("--only", default=",".join(SUITES),
                    help="comma-separated suites: " + ", ".join(SUITES))
    ap.add_argument("--json", action="store_true")
    args = ap.parse_args()

    dataset = Path(args.dataset)
    selected = [name.strip() for name in args.only.split(",") if name.strip()]
    unknown = [name for name in selected if name not in SUITES]
    if unknown:
        raise SystemExit(f"unknown suites: {unknown}")

    settings = Settings()
    missing: list[str] = []
    report: dict = {"dataset": str(dataset), "missing": missing}
    runners = {
        "structure": lambda: run_structure(dataset, missing),
        "context": lambda: run_context(dataset, settings, missing),
        "continuation": lambda: run_continuation(dataset, missing),
        "noise": lambda: run_noise(dataset, missing),
        "row_units": lambda: run_row_units(dataset, missing),
    }
    for name in selected:
        report[name] = runners[name]()

    if args.json:
        print(json.dumps(report, ensure_ascii=False, indent=1))
        return

    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(errors="replace")
    print(f"dataset: {dataset}")
    if "structure" in report:
        print_structure(report["structure"])
    if "context" in report:
        print_context(report["context"])
    if "continuation" in report:
        print_continuation(report["continuation"])
    if "noise" in report:
        print_noise(report["noise"])
    if "row_units" in report:
        print_row_units(report["row_units"])
    if missing:
        print("\nskipped (missing local gold/pred): " + ", ".join(missing))


if __name__ == "__main__":
    main()
