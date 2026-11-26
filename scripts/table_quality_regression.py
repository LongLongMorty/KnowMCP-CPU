#!/usr/bin/env python3
"""Golden-snapshot regression for table parsing and quality states.

The table-quality policy has unit tests built on synthetic grids.  This script
checks the real corpus instead: parse a fixed set of files and compare each
table's quality state, shape, header and text hash with a checked-in baseline.

    python scripts/table_quality_regression.py --tier fast
    python scripts/table_quality_regression.py --tier slow
    python scripts/table_quality_regression.py --tier all

The fast tier parses every native PDF plus the structured workbook (no page
needs OCR, about one second).  The slow tier adds two scanned PDFs and four
images (OCR, about two minutes) and is meant to be run explicitly.

Update the baseline only after reviewing the diff:

    python scripts/table_quality_regression.py --tier fast --update

The source corpus lives under ``data/`` and is gitignored.  When the dataset is
absent the script prints ``SKIP`` and exits 0; a missing file that the baseline
still lists is a failure.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import sys
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from knowmcp.parsers import ParserRegistry  # noqa: E402
from knowmcp.parsers.table_contract import is_table_metadata  # noqa: E402
from knowmcp.table_quality import quality_for_metadata  # noqa: E402

DEFAULT_DATASET = ROOT / "data" / "multimodal_table_recognition"
DEFAULT_FIXTURE = ROOT / "tests" / "fixtures" / "table_quality" / "expected.json"

SLOW_FILES = (
    "files/002.pdf",
    "files/004.pdf",
    "files/011.jpg",
    "files/022.png",
    "files/038.png",
    "files/086.png",
)

IMAGE_SUFFIXES = frozenset({".png", ".jpg", ".jpeg", ".bmp", ".tif", ".tiff", ".webp"})
STRUCTURED_SUFFIXES = frozenset(
    {".xlsx", ".xls", ".csv", ".tsv", ".md", ".markdown", ".html", ".htm"}
)

# Fields compared per table.  ``header`` is None for image grids (they carry no
# table_header metadata); the text hash still covers the OCR output.
SIGNATURE_FIELDS = (
    "page",
    "source",
    "status",
    "reasons",
    "quality_source",
    "rows",
    "cols",
    "header_rows",
    "header",
    "text_sha1",
)


def sha1_file(path: Path) -> str:
    digest = hashlib.sha1()
    with path.open("rb") as handle:
        for block in iter(lambda: handle.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()


def sha1_text(text: str) -> str:
    normalized = text.replace("\r\n", "\n").replace("\r", "\n")
    return hashlib.sha1(normalized.encode("utf-8")).hexdigest()


def normalize_text(text: Any) -> str | None:
    if text is None:
        return None
    return str(text).replace("\r\n", "\n").replace("\r", "\n")


def is_table_block(metadata: dict[str, Any]) -> bool:
    if is_table_metadata(metadata):
        return True
    if metadata.get("kind") != "image":
        return False
    if isinstance(metadata.get("table_grid"), dict):
        return True
    # A table-like image whose grid could not be recovered still carries a
    # stored review/abstain quality and belongs in the regression.
    quality = metadata.get("table_quality")
    return isinstance(quality, dict) and quality.get("status") in {"review", "abstain"}


def table_signature(metadata: dict[str, Any], text: str) -> dict[str, Any]:
    quality = quality_for_metadata(metadata) or {}
    grid = metadata.get("table_grid")
    if isinstance(grid, dict):
        rows = int(grid.get("n_rows") or 0)
        cols = int(grid.get("n_cols") or 0)
        header_rows = int(grid.get("header_rows") or 0)
        source = "image"
        header = None
    else:
        row_range = metadata.get("table_rows") or []
        if len(row_range) == 2:
            rows = int(row_range[1]) - int(row_range[0])
        else:
            rows = 0
        cols = int(metadata.get("table_columns") or 0)
        header_rows = int(metadata.get("table_header_rows") or 0)
        source = str(metadata.get("table_source") or "unknown")
        header = normalize_text(metadata.get("table_header"))
    return {
        "page": metadata.get("page"),
        "source": source,
        "status": quality.get("status"),
        "reasons": sorted(quality.get("reasons") or []),
        "quality_source": quality.get("source"),
        "rows": rows,
        "cols": cols,
        "header_rows": header_rows,
        "header": header,
        "text_sha1": sha1_text(text),
    }


def load_manifest(dataset: Path) -> dict[str, dict[str, Any]]:
    path = dataset / "files_manifest.json"
    if not path.exists():
        return {}
    payload = json.loads(path.read_text(encoding="utf-8"))
    return payload if isinstance(payload, dict) else {}


def infer_source_type(path: Path) -> str:
    suffix = path.suffix.lower()
    if suffix in IMAGE_SUFFIXES:
        return "image"
    if suffix in STRUCTURED_SUFFIXES:
        return "structured"
    return "document"


def selected_files(
    dataset: Path, tiers: set[str]
) -> list[tuple[str, str, str]]:
    """``(relative path, tier, source_type)`` for the requested tiers."""
    manifest = load_manifest(dataset)
    items: list[tuple[str, str, str]] = []
    if "fast" in tiers:
        for name, meta in manifest.items():
            if meta.get("source_type") == "native_pdf":
                items.append((f"files/{name}", "fast", "native_pdf"))
        items.append(("tests.xlsx", "fast", "structured"))
    if "slow" in tiers:
        for relative in SLOW_FILES:
            name = Path(relative).name
            source_type = str(manifest.get(name, {}).get("source_type") or "image")
            items.append((relative, "slow", source_type))
    return sorted(items)


def build_registry(*, need_ocr: bool) -> ParserRegistry:
    from knowmcp.config import OcrSettings
    from knowmcp.ocr import build_ocr

    ocr = build_ocr(OcrSettings())
    if ocr is None and need_ocr:
        print("WARNING: OCR is unavailable; slow-tier tables may be missing", file=sys.stderr)
    return ParserRegistry(ocr=ocr)


def collect_file(
    dataset: Path,
    relative: str,
    tier: str,
    source_type: str,
    registry: ParserRegistry,
) -> dict[str, Any] | None:
    path = dataset / relative
    if not path.is_file():
        return None
    blocks = registry.parser_for(path).parse(path)
    tables = [
        table_signature(block.metadata, block.text)
        for block in blocks
        if is_table_block(block.metadata)
    ]
    return {
        "path": relative,
        "sha1": sha1_file(path),
        "tier": tier,
        "source_type": source_type,
        "tables": tables,
    }


def compare(entry: dict[str, Any], actual: dict[str, Any]) -> list[str]:
    problems: list[str] = []
    if entry.get("sha1") != actual.get("sha1"):
        problems.append(
            f"sha1: expected {entry.get('sha1')}, got {actual.get('sha1')} "
            "(source file changed)"
        )
    expected_tables = entry.get("tables") or []
    actual_tables = actual.get("tables") or []
    if len(expected_tables) != len(actual_tables):
        problems.append(
            f"table count: expected {len(expected_tables)}, got {len(actual_tables)}"
        )
    for index, (expected, found) in enumerate(
        zip(expected_tables, actual_tables, strict=False)
    ):
        for field in SIGNATURE_FIELDS:
            if expected.get(field) != found.get(field):
                problems.append(
                    f"table[{index}].{field}: expected {expected.get(field)!r}, "
                    f"got {found.get(field)!r}"
                )
    return problems


def load_fixture(path: Path) -> dict[str, Any]:
    if not path.exists():
        raise FileNotFoundError(
            f"fixture not found: {path} (run with --update to create it)"
        )
    payload = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(payload, dict) or not isinstance(payload.get("files"), list):
        raise ValueError(f"invalid fixture: {path}")
    return payload


def save_fixture(path: Path, dataset: Path, files: list[dict[str, Any]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = {
        "version": 1,
        "dataset": dataset.name,
        "files": files,
    }
    path.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )


def emit_skip(message: str, as_json: bool) -> int:
    if as_json:
        print(json.dumps({"status": "skip", "reason": message}, ensure_ascii=False))
    else:
        print(f"SKIP: {message}")
    return 0


def run_update(
    dataset: Path, fixture: Path, tiers: set[str], *, as_json: bool
) -> int:
    old_files: list[dict[str, Any]] = []
    if fixture.exists():
        old_files = list(load_fixture(fixture).get("files") or [])
    old_by_path = {entry["path"]: entry for entry in old_files}

    manifest_exists = (dataset / "files_manifest.json").exists()
    has_fast_pdf = any(
        entry.get("tier") == "fast" and entry.get("source_type") == "native_pdf"
        for entry in old_files
    )
    if "fast" in tiers and not manifest_exists and has_fast_pdf:
        print(
            "ERROR: files_manifest.json is missing; refusing to update the fast "
            "tier (it would drop the PDF entries)",
            file=sys.stderr,
        )
        return 1
    if "fast" in tiers and not manifest_exists:
        print(
            "WARNING: files_manifest.json is missing; updating structured files only",
            file=sys.stderr,
        )

    registry = build_registry(need_ocr="slow" in tiers)
    merged = {
        path: entry
        for path, entry in old_by_path.items()
        if entry.get("tier") not in tiers
    }
    added = changed = kept = 0
    for relative, tier, source_type in selected_files(dataset, tiers):
        actual = collect_file(dataset, relative, tier, source_type, registry)
        if actual is None:
            if relative in old_by_path:
                merged[relative] = old_by_path[relative]
                kept += 1
                print(f"WARNING: missing source, keeping baseline: {relative}", file=sys.stderr)
            else:
                print(f"WARNING: missing source, not added: {relative}", file=sys.stderr)
            continue
        previous = old_by_path.get(relative)
        if previous is None:
            added += 1
        elif previous.get("sha1") != actual["sha1"] or previous.get("tables") != actual["tables"]:
            changed += 1
        merged[relative] = actual

    files = sorted(merged.values(), key=lambda entry: entry["path"])
    save_fixture(fixture, dataset, files)
    table_count = sum(len(entry.get("tables") or []) for entry in files)
    if as_json:
        print(
            json.dumps(
                {
                    "status": "updated",
                    "files": len(files),
                    "tables": table_count,
                    "added": added,
                    "changed": changed,
                    "kept": kept,
                },
                ensure_ascii=False,
            )
        )
    else:
        print(
            f"updated {fixture}: {len(files)} files, {table_count} tables "
            f"({added} added, {changed} changed, {kept} kept)"
        )
    return 0


def run_check(
    dataset: Path, fixture: Path, tiers: set[str], *, as_json: bool
) -> int:
    try:
        payload = load_fixture(fixture)
    except (FileNotFoundError, ValueError) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1
    entries = [
        entry
        for entry in payload.get("files") or []
        if entry.get("tier") in tiers
    ]
    if not entries:
        return emit_skip(f"no baseline entries for tier {sorted(tiers)}", as_json)

    registry = build_registry(need_ocr="slow" in tiers)
    failures: list[dict[str, Any]] = []
    checked_tables = 0
    for entry in entries:
        relative = entry["path"]
        actual = collect_file(
            dataset,
            relative,
            entry.get("tier", ""),
            entry.get("source_type", "unknown"),
            registry,
        )
        if actual is None:
            failures.append({"path": relative, "problems": ["source file missing"]})
            if not as_json:
                print(f"FAIL  {relative}: source file missing")
            continue
        checked_tables += len(entry.get("tables") or [])
        problems = compare(entry, actual)
        if problems:
            failures.append({"path": relative, "problems": problems})
            if not as_json:
                print(f"FAIL  {relative}")
                for problem in problems:
                    print(f"      {problem}")
        elif not as_json:
            count = len(entry.get("tables") or [])
            print(f"PASS  {relative}  ({count} tables)")

    status = "pass" if not failures else "fail"
    if as_json:
        print(
            json.dumps(
                {
                    "status": status,
                    "tier": sorted(tiers),
                    "checked_files": len(entries),
                    "checked_tables": checked_tables,
                    "failures": failures,
                },
                ensure_ascii=False,
            )
        )
    else:
        print(
            f"{status}: checked {len(entries)} files, {checked_tables} tables; "
            f"{len(failures)} failed"
        )
    return 0 if not failures else 1


def run_dump(dataset: Path, relative: str) -> int:
    path = dataset / relative
    if not path.is_file():
        print(f"ERROR: source file not found: {path}", file=sys.stderr)
        return 1
    manifest = load_manifest(dataset)
    source_type = str(manifest.get(path.name, {}).get("source_type") or infer_source_type(path))
    tier = "slow" if relative in SLOW_FILES else "fast"
    registry = build_registry(need_ocr=tier == "slow")
    entry = collect_file(dataset, relative, tier, source_type, registry)
    print(json.dumps(entry, ensure_ascii=False, indent=2))
    return 0


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument(
        "--tier",
        choices=("fast", "slow", "all"),
        default="fast",
        help="baseline tier to check or update (default: fast)",
    )
    parser.add_argument(
        "--update",
        action="store_true",
        help="rewrite the baseline for the selected tier",
    )
    parser.add_argument("--json", action="store_true", dest="as_json", help="machine-readable output")
    parser.add_argument(
        "--dump",
        metavar="PATH",
        help="parse one file (relative to --dataset) and print its signature",
    )
    parser.add_argument("--dataset", type=Path, default=DEFAULT_DATASET)
    parser.add_argument("--fixture", type=Path, default=DEFAULT_FIXTURE)
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    dataset: Path = args.dataset
    if not dataset.is_dir():
        return emit_skip(f"dataset not found: {dataset}", args.as_json)

    if args.dump:
        return run_dump(dataset, args.dump)

    tiers = {"fast", "slow"} if args.tier == "all" else {args.tier}
    if args.update:
        return run_update(dataset, args.fixture, tiers, as_json=args.as_json)
    return run_check(dataset, args.fixture, tiers, as_json=args.as_json)


if __name__ == "__main__":
    raise SystemExit(main())
