"""B0: full-corpus native PDF table extraction audit, without indexing or models."""
from __future__ import annotations

import argparse
import hashlib
import html
import json
import re
import threading
import time
from pathlib import Path

import psutil

RECIPE = "b0-native-grid-v1"
NUMERIC = re.compile(r"(?<![\d.,])\(?[-+−]?\d[\d,]*(?:\.\d+)?\)?%?(?![\d.,])")
PRIMARY = {"income", "balance_sheet"}
# Frozen before extraction: these are screening thresholds, not financial accuracy claims.
POLICY = {"max_page_errors": 0, "min_primary_same_row_rate": 0.95,
          "required_total_assets_same_row": 5, "min_field_review_facts": 30,
          "required_field_review_accuracy": 1.0, "max_extract_seconds": 300,
          "max_peak_rss_mb": 1024}


def squash(value):
    return "".join((value or "").split())


def contains(text, needle):
    """Whitespace tolerant; numeric matches cannot hide inside another number."""
    text, needle = squash(text), squash(needle)
    if not needle:
        return False
    if any(c.isdigit() for c in needle):
        return re.search(r"(?<![\d.,])" + re.escape(needle) + r"(?![\d.,])", text) is not None
    return needle in text


def grid_signals(rows):
    """Suspicion signals only: a rectangular grid is not verified semantics."""
    width = max(map(len, rows), default=0)
    cells = [squash(c) for row in rows for c in row]
    nonempty = [c for c in cells if c]
    empty_columns = [i for i in range(width) if all(i >= len(r) or not squash(r[i]) for r in rows)]
    symbols = sum(c in {"(", ")", "（", "）", "-", "–", "—", "%"} for c in nonempty)
    return {"rows": len(rows), "columns": width, "nonempty_cells": len(nonempty),
            "empty_cell_ratio": 1 - len(nonempty) / len(cells) if cells else 1,
            "all_empty_columns": empty_columns, "symbol_only_cells": symbols,
            "numeric_cells": sum(bool(NUMERIC.search(c)) for c in nonempty),
            "replacement_chars": sum(c.count("\ufffd") for c in nonempty),
            "ragged": any(len(r) != width for r in rows)}


def match_case(page, case):
    """Coverage diagnostics, never field-level correctness or retrieval accuracy."""
    evidence = case["evidence"]
    matches = []
    value_cells = []
    for table in page["tables"]:
        if any(c.isdigit() for c in evidence[-1]):
            value_cells.extend({"table_id": table["table_id"], "row": ri, "column": ci,
                                "value_raw": cell}
                               for ri, row in enumerate(table["rows"]) for ci, cell in enumerate(row)
                               if contains(cell, evidence[-1]))
        flat = "\u241f".join(c or "" for row in table["rows"] for c in row)
        same_table = all(contains(flat, piece) for piece in evidence)
        row_indices = [i for i, row in enumerate(table["rows"])
                       if all(contains("\u241f".join(c or "" for c in row), piece) for piece in evidence)]
        if same_table or row_indices:
            matches.append({"table_id": table["table_id"], "same_table": same_table,
                            "same_row_indices": row_indices})
    return {"id": case["id"], "file": case["file"], "page": case["canonical_page"],
            "category": case["category"], "evidence": evidence,
            "page_text_contains_evidence": all(contains(page.get("text", ""), p) for p in evidence),
            "same_table": any(m["same_table"] for m in matches),
            "same_row": any(m["same_row_indices"] for m in matches), "matches": matches,
            "value_cells": value_cells, "expected_value_present": bool(value_cells)}


def extract_page(page, source, file_hash, strategy):
    # Copy every value before the next page is accessed: PyMuPDF Table objects
    # depend on page lifetime. Never fill missing cells or inherit headers here.
    started = time.perf_counter()
    record = {"file": source.name, "file_hash": file_hash, "page": page.number + 1,
              "page_size": list(page.rect), "tables": [], "errors": []}
    try:
        record["text"] = page.get_text()
        found = page.find_tables(strategy=strategy)
        for index, table in enumerate(found.tables):
            rows = table.extract()
            record["tables"].append({
                "table_id": f"{file_hash[:16]}:p{page.number + 1}:t{index}",
                "bbox": list(table.bbox), "rows": rows,
                "row_cells": [[list(c) if c else None for c in r.cells] for r in table.rows],
                "header": {"names": list(table.header.names), "external": table.header.external,
                           "bbox": list(table.header.bbox),
                           "cells": [list(c) if c else None for c in table.header.cells]},
                "signals": grid_signals(rows)})
    except Exception as exc:  # noqa: BLE001
        record["errors"].append(f"{type(exc).__name__}: {exc}")
    record["elapsed_ms"] = (time.perf_counter() - started) * 1000
    return record


class Resources:
    def __init__(self):
        self.process = psutil.Process()
        self.stop = threading.Event()
        self.peak_rss = self.process.memory_info().rss
        self.samples = []
        self.started = time.perf_counter()
        self.cpu_started = self.process.cpu_times()
        self.thread = threading.Thread(target=self.sample, daemon=True)

    def sample(self):
        while not self.stop.is_set():
            rss = self.process.memory_info().rss
            self.peak_rss = max(self.peak_rss, rss)
            self.samples.append({"seconds": time.perf_counter() - self.started, "rss_bytes": rss})
            self.stop.wait(0.1)

    def finish(self):
        self.stop.set()
        self.thread.join()
        self.peak_rss = max(self.peak_rss, self.process.memory_info().rss)
        cpu = self.process.cpu_times()
        elapsed = time.perf_counter() - self.started
        cpu_seconds = cpu.user + cpu.system - self.cpu_started.user - self.cpu_started.system
        return {"elapsed_seconds": elapsed, "cpu_seconds": cpu_seconds,
                "average_cpu_cores": cpu_seconds / elapsed,
                "peak_rss_mb": self.peak_rss / 1e6, "samples": self.samples}


def save(path, value):
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2), encoding="utf-8")


def analyze(out, cases):
    config = json.loads((out / "config.json").read_text(encoding="utf-8"))
    if config.get("recipe") != RECIPE or config.get("policy") != POLICY:
        raise ValueError("Extraction recipe or gate policy changed; run a fresh extraction")
    if config.get("cases_sha256") != cases_digest(cases):
        raise ValueError("Question set changed since extraction")
    pages = []
    with (out / "pages.jsonl").open(encoding="utf-8") as stream:
        for line in stream:
            pages.append(json.loads(line))
    lookup = {(p["file"], p["page"]): p for p in pages}
    numeric = [c for c in cases if c["category"] != "narrative"]
    checks = [match_case(lookup.get((c["file"], c["canonical_page"]), {"tables": []}), c) for c in numeric]
    primary = [c for c in checks if c["category"] in PRIMARY]
    assets = [c for c in checks if c["id"].endswith("-05") and c["category"] == "balance_sheet"]
    tables = [t for p in pages for t in p["tables"]]
    resources = json.loads((out / "resources.json").read_text(encoding="utf-8"))
    primary_rate = sum(c["same_row"] for c in primary) / len(primary) if primary else 0
    complete = (len(pages) == sum(f["pages"] for f in config["files"])
                and len(lookup) == len(pages) and all((f["file"], i) in lookup
                    for f in config["files"] for i in range(1, f["pages"] + 1)))
    screening = {
        "all_pages_processed": complete,
        "no_page_errors": sum(bool(p["errors"]) for p in pages) <= POLICY["max_page_errors"],
        "primary_same_row_95pct": len(primary) >= 30 and primary_rate >= POLICY["min_primary_same_row_rate"],
        "total_assets_5_of_5": len(assets) == 5 and sum(c["same_row"] for c in assets) == POLICY["required_total_assets_same_row"],
        "extraction_under_300s": resources["elapsed_seconds"] <= POLICY["max_extract_seconds"],
        "rss_under_1024mb": resources["peak_rss_mb"] <= POLICY["max_peak_rss_mb"],
    }
    # Independently reviewed field oracle is separate from grid completeness.
    # Never auto-pass the semantic gate just because the answer occurs in a table.
    review_path = out / "field-review.json"
    reviews = json.loads(review_path.read_text(encoding="utf-8")) if review_path.exists() else []
    valid_reviews = validate_reviews(reviews, lookup, cases)
    reviewed_primary = [r for r in valid_reviews if r["case_id"] in {c["id"] for c in primary}]
    semantic = (len({r["case_id"] for r in reviewed_primary}) >= POLICY["min_field_review_facts"]
                and all(r["correct"] for r in reviewed_primary))
    decision = "go_b_c_pilot" if all(screening.values()) and semantic else (
        "hold_repair_extraction" if not all(screening.values()) else "hold_pending_field_review")
    summary = {"recipe": RECIPE, "strategy": config["strategy"], "policy": POLICY,
               "pages": len(pages), "pages_with_tables": sum(bool(p["tables"]) for p in pages),
               "table_candidates": len(tables), "page_errors": sum(bool(p["errors"]) for p in pages),
               "tables_with_empty_columns": sum(bool(t["signals"]["all_empty_columns"]) for t in tables),
               "tables_with_symbol_fragments": sum(bool(t["signals"]["symbol_only_cells"]) for t in tables),
               "ragged_tables": sum(t["signals"]["ragged"] for t in tables),
               "numeric_cases": len(checks), "numeric_same_table": sum(c["same_table"] for c in checks),
               "numeric_same_row": sum(c["same_row"] for c in checks),
               "primary_cases": len(primary), "primary_same_row": sum(c["same_row"] for c in primary),
               "primary_value_present": sum(c["expected_value_present"] for c in primary),
               "primary_failed_same_row_ids": [c["id"] for c in primary if not c["same_row"]],
               "total_assets_same_row": sum(c["same_row"] for c in assets),
               "screening": screening, "reviewed_primary_facts": len({r["case_id"] for r in reviewed_primary}),
               "reviewed_primary_correct": sum(r["correct"] for r in reviewed_primary),
               "field_review_failed_ids": [r["case_id"] for r in reviewed_primary if not r["correct"]],
               "semantic_gate_pass": semantic, "decision": decision,
               "resources": {k: v for k, v in resources.items() if k != "samples"},
               "per_file": [{"file": f, "pages": len(pp), "pages_with_tables": sum(bool(p["tables"]) for p in pp),
                             "tables": sum(len(p["tables"]) for p in pp),
                             "primary_cases": sum(c["file"] == f for c in primary),
                             "primary_same_row": sum(c["file"] == f and c["same_row"] for c in primary),
                             "errors": sum(bool(p["errors"]) for p in pp)}
                            for f in sorted({p["file"] for p in pages})
                            for pp in [[p for p in pages if p["file"] == f]]],
               "limitations": ["Candidate counts are not table detection recall or precision.",
                               "Same-row matching is not period, currency or unit correctness.",
                               "No OCR, header reconstruction, index changes or retrieval evaluation."]}
    save(out / "summary.json", summary)
    save(out / "case-checks.json", checks)
    build_review_html(out, pages, checks)
    print(json.dumps(summary, ensure_ascii=True), flush=True)
    return summary


def validate_reviews(reviews, lookup, cases):
    """Require traceable original cells and explicit reviewer decisions."""
    valid = []
    seen = set()
    by_id = {c["id"]: c for c in cases}
    for review in reviews:
        key = review["case_id"]
        if key in seen:
            raise ValueError(f"Duplicate field review: {key}")
        seen.add(key)
        case = by_id[key]
        if (review["file"], review["page"]) != (case["file"], case["canonical_page"]):
            raise ValueError(f"Reviewed source does not match the frozen case: {key}")
        page = lookup[(review["file"], review["page"])]
        table = next(t for t in page["tables"] if t["table_id"] == review["table_id"])
        if any(type(review[k]) is not int or review[k] < 0 for k in ("row", "column")):
            raise ValueError(f"Review coordinates must be nonnegative integers: {key}")
        raw = table["rows"][review["row"]][review["column"]]
        if raw != review["value_raw"]:
            raise ValueError(f"Stale reviewed cell: {key}")
        for field in ("period_raw", "unit_raw", "metric_raw", "reviewer", "notes"):
            if not review.get(field):
                raise ValueError(f"Missing reviewed field {field}: {key}")
        if not isinstance(review.get("correct"), bool):
            raise ValueError(f"Missing reviewer decision: {key}")
        checks = review.get("checks", {})
        required = {"metric", "period", "value", "currency", "unit"}
        if set(checks) != required or not all(isinstance(v, bool) for v in checks.values()):
            raise ValueError(f"Review must explicitly check metric/period/value/currency/unit: {key}")
        if review["correct"] != all(checks.values()):
            raise ValueError(f"Review decision disagrees with field checks: {key}")
        valid.append(review)
    return valid


def cases_digest(cases):
    return hashlib.sha256(json.dumps(cases, ensure_ascii=True, sort_keys=True).encode()).hexdigest()


def render_targets(corpus, out, cases):
    import pymupdf

    preview = out / "preview"
    preview.mkdir(exist_ok=True)
    config = json.loads((out / "config.json").read_text(encoding="utf-8"))
    for source in config["files"]:
        targets = sorted({c["canonical_page"] for c in cases
                          if c["file"] == source["file"] and c["category"] != "narrative"})
        with (corpus / source["file"]).open("rb") as stream:
            if hashlib.file_digest(stream, "sha256").hexdigest() != source["sha256"]:
                raise ValueError("Source changed since extraction; cannot create a reliable preview")
        with pymupdf.open(corpus / source["file"]) as doc:
            for page in targets:
                doc[page - 1].get_pixmap(matrix=pymupdf.Matrix(1.7, 1.7)).save(
                    preview / f'{source["sha256"][:16]}-p{page}.png')


def build_review_html(out, pages, checks):
    esc = lambda v: html.escape(str(v or ""))  # noqa: E731
    body = []
    for page in pages:
        if not page["tables"]:
            continue
        relevant = [c for c in checks if (c["file"], c["page"]) == (page["file"], page["page"])]
        body.append(f'<section data-file="{esc(page["file"])}"><h2>{esc(page["file"])} · PDF {page["page"]}</h2>')
        for c in relevant:
            body.append(f'<p>{esc(c["id"])} · 同行={c["same_row"]} · {esc(c["evidence"])}</p>')
        image = f'preview/{page["file_hash"][:16]}-p{page["page"]}.png'
        if relevant and (out / image).exists():
            body.append(f'<details><summary>展开原 PDF 页核对</summary><img loading="lazy" style="max-width:100%" src="{image}"></details>')
        for table in page["tables"]:
            body.append(f'<details {"open" if relevant else ""}><summary>{esc(table["table_id"])} · {esc(table["signals"])}</summary>')
            body.append(f'<p>bbox: {esc(table["bbox"])} · 原始表头: {esc(table["header"]["names"])}</p><table>')
            for i, row in enumerate(table["rows"]):
                body.append(f'<tr><th>{i}</th>' + ''.join(f'<td title="column {j}">{esc(c)}</td>' for j, c in enumerate(row)) + '</tr>')
            body.append('</table></details>')
        body.append('</section>')
    content = ('<!doctype html><meta charset="utf-8"><title>B0 表格抽取核对</title>'
               '<style>body{font:14px sans-serif;margin:24px}table{border-collapse:collapse}'
               'td,th{border:1px solid #aaa;padding:4px;white-space:pre-wrap}section{margin:24px 0}'
               'summary{cursor:pointer;margin:10px 0}input{padding:8px;position:sticky;top:0}</style>'
               '<h1>B0 原始表格候选核对</h1><p>行列号从 0 开始；未经表头重建。检测到网格不代表财务语义正确。</p>'
               '<input placeholder="按文件名过滤" oninput="document.querySelectorAll(\'section\').forEach(s=>s.hidden=!s.dataset.file.includes(this.value))">'
               + ''.join(body))
    (out / "review.html").write_text(content, encoding="utf-8")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--corpus", required=True)
    parser.add_argument("--out-dir", required=True)
    parser.add_argument("--queries", required=True)
    parser.add_argument("--strategy", choices=["lines", "lines_strict", "text"], default="lines")
    parser.add_argument("--analyze-only", action="store_true")
    parser.add_argument("--render-targets", action="store_true")
    parser.add_argument("--field-review", help="Independently reviewed JSON cells for this extraction recipe")
    parser.add_argument("--fail-on-hold", action="store_true", help="Exit 2 unless both gates pass")
    args = parser.parse_args()
    corpus, out = Path(args.corpus).resolve(), Path(args.out_dir).resolve()
    cases = json.loads(Path(args.queries).read_text(encoding="utf-8"))
    if args.analyze_only:
        if args.field_review:
            save(out / "field-review.json", json.loads(Path(args.field_review).read_text(encoding="utf-8")))
        if args.render_targets:
            render_targets(corpus, out, cases)
        summary = analyze(out, cases)
        if args.fail_on_hold and summary["decision"] != "go_b_c_pilot":
            raise SystemExit(2)
        return
    import pymupdf

    out.mkdir(parents=True, exist_ok=True)
    if (out / "config.json").exists() or (out / "pages.jsonl").exists():
        raise SystemExit("Use a fresh output directory, or --analyze-only")
    files = []
    for source in sorted(corpus.glob("*.pdf")):
        with source.open("rb") as stream:
            digest = hashlib.file_digest(stream, "sha256").hexdigest()
        with pymupdf.open(source) as doc:
            files.append({"file": source.name, "sha256": digest, "pages": len(doc)})
    if not files:
        raise SystemExit("No PDFs found")
    save(out / "config.json", {"recipe": RECIPE, "pymupdf": pymupdf.VersionBind,
                               "strategy": args.strategy, "policy": POLICY, "files": files,
                               "cases_sha256": cases_digest(cases),
                               "queries_sha256": hashlib.sha256(Path(args.queries).read_bytes()).hexdigest()})
    monitor = Resources()
    monitor.thread.start()
    try:
        with (out / "pages.jsonl").open("w", encoding="utf-8") as stream:
            for source in files:
                with pymupdf.open(corpus / source["file"]) as doc:
                    for page in doc:
                        record = extract_page(page, corpus / source["file"], source["sha256"], args.strategy)
                        stream.write(json.dumps(record, ensure_ascii=False) + "\n")
                        if record["page"] % 25 == 0 or record["page"] == len(doc):
                            stream.flush()
                            print(f'{source["file"]}: {record["page"]}/{len(doc)}', flush=True)
    finally:
        save(out / "resources.json", monitor.finish())
    if args.render_targets:
        render_targets(corpus, out, cases)
    if args.field_review:
        save(out / "field-review.json", json.loads(Path(args.field_review).read_text(encoding="utf-8")))
    summary = analyze(out, cases)
    if args.fail_on_hold and summary["decision"] != "go_b_c_pilot":
        raise SystemExit(2)


if __name__ == "__main__":
    main()
