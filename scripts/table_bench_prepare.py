#!/usr/bin/env python3
"""Normalise the multimodal table benchmark (tests.xlsx) into JSONL.

The workbook is the editing source and is never modified.  This script:

- repairs the known file-name typos (58.pdf/59.pdf/0060.pdf -> 058/059/060)
- repairs id 63, whose question text sits in the question_type column
- tags every record with source_type (native_pdf / scanned_pdf / image)
- records the content sha1 so duplicate images can be grouped
- validates ids, file references, question_type and answer_format

Outputs (next to tests.xlsx):

    questions.jsonl       one record per question, answer=null
    files_manifest.json   file -> sha1 / size / pages / text chars
    prepare_report.json   counts and every issue that was auto-fixed

    python scripts/table_bench_prepare.py
"""

from __future__ import annotations

import argparse
import hashlib
import json
from collections import Counter, defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_DIR = ROOT / "data" / "multimodal_table_recognition"

# Zero-padding typos in the workbook.  The files on disk use the padded names.
FILE_ALIASES = {
    "58.pdf": "058.pdf",
    "59.pdf": "059.pdf",
    "0060.pdf": "060.pdf",
}

QUESTION_TYPES = {"extract", "thinking", "structure"}
ANSWER_FORMATS = {"string", "number", "json_array", "json"}


def sha1(path: Path) -> str:
    digest = hashlib.sha1()
    with path.open("rb") as handle:
        for block in iter(lambda: handle.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()


def pdf_info(path: Path) -> tuple[int, int]:
    """(pages, text chars across the whole document)."""
    import pymupdf

    with pymupdf.open(path) as document:
        pages = len(document)
        chars = sum(len(page.get_text("text").strip()) for page in document)
    return pages, chars


def read_workbook(path: Path) -> list[dict]:
    import openpyxl

    workbook = openpyxl.load_workbook(path, data_only=True)
    sheet = workbook["Sheet1"]
    rows = list(sheet.iter_rows(values_only=True))
    header = [str(cell or "").strip() for cell in rows[0]]
    records = []
    for row in rows[1:]:
        if not any(value not in (None, "") for value in row):
            continue
        records.append(dict(zip(header, row, strict=False)))
    return records


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.split("\n", 1)[0])
    parser.add_argument("--dir", default=str(DEFAULT_DIR))
    args = parser.parse_args()
    root = Path(args.dir)
    files_dir = root / "files"

    raw = read_workbook(root / "tests.xlsx")
    issues: list[str] = []

    # ---------------------------------------------------------------- files
    manifest: dict[str, dict] = {}
    for path in sorted(files_dir.iterdir()):
        if not path.is_file():
            continue
        info = {
            "sha1": sha1(path),
            "size": path.stat().st_size,
            "suffix": path.suffix.lower(),
        }
        if path.suffix.lower() == ".pdf":
            pages, chars = pdf_info(path)
            info.update(pages=pages, text_chars=chars)
            info["source_type"] = "native_pdf" if chars > 200 * pages else "scanned_pdf"
        else:
            info["source_type"] = "image"
        manifest[path.name] = info

    # ---------------------------------------------------------------- records
    records: list[dict] = []
    seen_ids: set[int] = set()
    for item in raw:
        question_id = int(item["id"])
        if question_id in seen_ids:
            issues.append(f"duplicate id {question_id}")
        seen_ids.add(question_id)

        file_name = str(item.get("file_name") or "").strip()
        if file_name in FILE_ALIASES:
            issues.append(f"id {question_id}: {file_name} -> {FILE_ALIASES[file_name]}")
            file_name = FILE_ALIASES[file_name]

        question_type = str(item.get("question_type") or "").strip()
        question = str(item.get("question") or "").strip()
        if question_type not in QUESTION_TYPES:
            issues.append(
                f"id {question_id}: question_type {question_type!r} is a question; set to 'extract'"
            )
            question_type = "extract"
            # In this row the question text also sits in the question_type column.
            if not question:
                question = str(item.get("question_type") or "").strip()

        answer_format = str(item.get("answer_format") or "").strip()
        if answer_format not in ANSWER_FORMATS:
            issues.append(f"id {question_id}: unknown answer_format {answer_format!r}")
            answer_format = "string"

        meta = manifest.get(file_name)
        if meta is None:
            issues.append(f"id {question_id}: missing file {file_name}")

        records.append(
            {
                "id": question_id,
                "file": file_name,
                "source_type": meta["source_type"] if meta else "missing",
                "page": meta.get("pages") == 1 and 1 or None,
                "table_index": None,
                "table_hint": str(item.get("table_hint") or "").strip(),
                "question_type": question_type,
                "question": question,
                "answer_format": answer_format,
                "answer": None,
                "answerable": None,
                "content_sha1": meta["sha1"] if meta else None,
                "notes": "",
            }
        )

    # duplicate content groups (different file names, same bytes)
    by_file: dict[str, str] = {}
    for record in records:
        if record["content_sha1"]:
            by_file[record["file"]] = record["content_sha1"]
    groups: dict[str, list[str]] = defaultdict(list)
    for file_name, digest in by_file.items():
        groups[digest].append(file_name)
    for digest, files in groups.items():
        if len(files) > 1:
            issues.append(f"duplicate content {digest[:12]}: files {files}")
            for record in records:
                if record["file"] in files:
                    others = [other for other in files if other != record["file"]]
                    record["notes"] = f"same content as {others}"

    # ---------------------------------------------------------------- report
    by_source = Counter(record["source_type"] for record in records)
    by_type = Counter(record["question_type"] for record in records)
    by_format = Counter(record["answer_format"] for record in records)
    unused = sorted(set(manifest) - {record["file"] for record in records})

    (root / "questions.jsonl").write_text(
        "\n".join(json.dumps(record, ensure_ascii=False) for record in records),
        encoding="utf-8",
    )
    (root / "files_manifest.json").write_text(
        json.dumps(manifest, ensure_ascii=False, indent=1), encoding="utf-8"
    )
    report = {
        "questions": len(records),
        "files": len(manifest),
        "by_source_type": dict(by_source),
        "by_question_type": dict(by_type),
        "by_answer_format": dict(by_format),
        "unused_files": unused,
        "issues": issues,
    }
    (root / "prepare_report.json").write_text(
        json.dumps(report, ensure_ascii=False, indent=1), encoding="utf-8"
    )

    print(json.dumps({k: report[k] for k in ("questions", "files", "by_source_type")},
                     ensure_ascii=False))
    print(f"issues: {len(issues)} (see prepare_report.json)")
    print(f"unused files: {unused}")


if __name__ == "__main__":
    main()
