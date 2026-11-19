#!/usr/bin/env python3
"""Evaluate the frozen held-out table set — no tuning.

    python scripts/table_generalization_report.py
    python scripts/table_generalization_report.py --json

The manifest lives at ``data/multimodal_table_recognition/generalization/
held_out.json``.  Image tables go through ``parse_grid``; PDF tables are
reported as skipped until the native text-layer path is implemented.
"""

from __future__ import annotations

import argparse
import json
import sys
from collections import defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "scripts"))

from table_structure_baseline import build_grid  # noqa: E402
from table_structure_eval import Cell, Grid, evaluate  # noqa: E402

DS = ROOT / "data" / "multimodal_table_recognition"
MANIFEST = DS / "generalization" / "held_out.json"


def _grid(data: dict) -> Grid:
    return Grid(
        table_id=data["table_id"],
        n_rows=data["n_rows"],
        n_cols=data["n_cols"],
        header_rows=data.get("header_rows", 0),
        header_cols=data.get("header_cols", 0),
        cells=[Cell(**cell) for cell in data.get("cells", [])],
    )


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.split("\n", 1)[0])
    ap.add_argument("--manifest", default=str(MANIFEST))
    ap.add_argument("--json", action="store_true")
    args = ap.parse_args()

    manifest = json.loads(Path(args.manifest).read_text(encoding="utf-8"))
    results = []
    for table in manifest.get("tables", []):
        if table.get("kind") != "image":
            results.append({**table, "skipped": "pdf path not implemented"})
            continue
        gold = Grid.load(DS / table["gold"])
        pred_dict = build_grid(table["file"], merge=True, scale=table.get("scale"))
        pred = _grid(pred_dict)
        metrics = evaluate(gold, pred)
        results.append({
            "id": table["id"],
            "category": table["category"],
            "gold": [gold.n_rows, gold.n_cols],
            "pred": [pred.n_rows, pred.n_cols],
            "confidence": pred_dict.get("confidence"),
            "strategy": pred_dict.get("strategy"),
            "needs_review": pred_dict.get("needs_review"),
            "row_density": pred_dict.get("row_density"),
            "strict_f1": metrics["triplet_strict"]["f1"],
            "soft_f1": metrics["triplet_soft"]["f1"],
            "cell_f1": metrics["cell"]["f1"],
        })

    by_category: dict[str, list[float]] = defaultdict(list)
    parsed: list[float] = []
    review: list[float] = []
    for result in results:
        if "strict_f1" not in result:
            continue
        by_category[result["category"]].append(result["strict_f1"])
        (review if result.get("needs_review") else parsed).append(result["strict_f1"])

    if args.json:
        print(json.dumps({"frozen": manifest.get("frozen", True),
                          "results": results,
                          "categories": {
                              name: sum(values) / len(values)
                              for name, values in by_category.items()
                          },
                          "parsed_rate": len(parsed) / max(len(parsed) + len(review), 1),
                          "parsed_f1": sum(parsed) / len(parsed) if parsed else None,
                          "review_f1": sum(review) / len(review) if review else None,
                          }, ensure_ascii=False, indent=1))
        return

    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(errors="replace")
    print(f"held-out: {len(manifest.get('tables', []))} tables "
          f"(frozen={manifest.get('frozen', True)})")
    print("table  category             gold    pred    conf  dens  review  strict F1  cell F1")
    for result in results:
        if "skipped" in result:
            print(f"{result['id']:5s}  {result['category']:20s} skipped ({result['skipped']})")
            continue
        print(f"{result['id']:5s}  {result['category']:20s} "
              f"{result['gold'][0]}x{result['gold'][1]:<4d}  "
              f"{result['pred'][0]}x{result['pred'][1]:<4d}  "
              f"{result['confidence']:.2f}  {result['row_density']:.2f}  "
              f"{str(result['needs_review']):5s}  "
              f"{result['strict_f1']:8.3f}  {result['cell_f1']:7.3f}")
    print("\ncategory means (strict F1):")
    for name, values in sorted(by_category.items()):
        print(f"  {name:20s} {sum(values) / len(values):.3f} (n={len(values)})")
    total = len(parsed) + len(review)
    print("\ncoverage vs accuracy:")
    print(f"  parsed_rate {len(parsed)}/{total} = {len(parsed) / max(total, 1):.2f}")
    print(f"  parsed F1   {sum(parsed) / len(parsed):.3f}" if parsed else "  parsed F1   -")
    print(f"  review F1   {sum(review) / len(review):.3f}" if review else "  review F1   -")


if __name__ == "__main__":
    main()
