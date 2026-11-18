#!/usr/bin/env python3
"""A/B the OCR table reading: flat OCR vs box-based row reconstruction.

Indexes the table screenshots twice into separate stores — once with layout off
and no junk filtering ("old", flat OCR line order), once with the product's
box-based rows + confidence/symbol filtering ("new") — then runs the drafted QA
questions and compares evidence recall.

    python scripts/eval_ab_tables.py
    python scripts/eval_ab_tables.py --dataset data/eval/ocr_eval_dataset --limit 5

Evidence hit = the returned chunk comes from the expected image AND contains the
answer text (whitespace/commas ignored). Labels come from
``qa_benchmark.draft.jsonl`` and are drafts, so treat the numbers as directional.
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from knowmcp.config import Settings  # noqa: E402
from knowmcp.embeddings import build_embedding_provider  # noqa: E402
from knowmcp.indexing import IndexPipeline, IndexState  # noqa: E402
from knowmcp.parsers import ParserRegistry  # noqa: E402
from knowmcp.rerank import build_reranker  # noqa: E402
from knowmcp.services import RetrievalService  # noqa: E402
from knowmcp.vectorstore import SearchMode, SqliteVectorStore  # noqa: E402

_WS = re.compile(r"[ \t,，\u00a0]")


def _norm(text: str) -> str:
    return _WS.sub("", str(text or ""))


def _load_queries(path: Path, min_digits: int) -> list[dict]:
    queries = []
    for line in path.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        rec = json.loads(line)
        qa = (rec.get("qa_pairs") or [{}])[0]
        answer = str(qa.get("answer_text") or "")
        if answer in {"", "[待填]"}:
            continue
        if len(re.sub(r"\D", "", answer)) < min_digits and "." not in answer:
            continue  # row numbers / years are not evidence
        queries.append({
            "id": rec.get("sample_id", ""),
            "query": qa.get("question", ""),
            "source": Path(rec.get("file_path", "")).name,
            "answer": answer,
        })
    return queries


def _registry(settings: Settings, ocr, *, new: bool) -> ParserRegistry:
    return ParserRegistry(
        ocr=ocr,
        ocr_min_chars=settings.ocr.min_text_chars,
        pdf_dpi=settings.ocr.pdf_dpi,
        embedded_images=settings.ocr.embedded_images,
        embedded_images_min_page_chars=settings.ocr.embedded_images_min_page_chars,
        min_image_pixels=settings.ocr.min_image_pixels,
        max_image_pixels=settings.ocr.max_image_pixels,
        max_image_aspect_ratio=settings.ocr.max_image_aspect_ratio,
        ocr_min_confidence=0.5 if new else 0.0,
        ocr_layout_rows=new,
        ocr_garbled_page=new,
        spreadsheet_rows_per_block=settings.indexing.spreadsheet_rows_per_block,
        spreadsheet_max_blocks=settings.indexing.max_chunks_per_file,
        office_enabled=settings.office.enabled,
        office_soffice=settings.office.soffice_path,
        office_timeout=settings.office.timeout,
        html_to_markdown=settings.parsers.html_to_markdown,
    )


def _run(settings: Settings, corpus: Path, queries: list[dict], config: str, *, new: bool,
         limit: int) -> dict:
    out = settings.data_dir / "eval" / "ab_tables" / config
    out.mkdir(parents=True, exist_ok=True)
    store = SqliteVectorStore(out / "vectors.db")
    state = IndexState(out / "manifest.db")
    embedding = build_embedding_provider(settings.embedding)
    pipeline = IndexPipeline(settings, embedding, store, state)
    pipeline._registry = _registry(settings, pipeline.ocr, new=new)  # noqa: SLF001
    try:
        stats = pipeline.index_path("tables", corpus, include=["*.png"], force=True)
        print(f"[{config}] files={stats.files_indexed} chunks={stats.chunks_written} "
              f"({stats.elapsed_seconds}s)")
    finally:
        pipeline.close()

    retrieval = RetrievalService(embedding, store, reranker=build_reranker(settings.rerank))
    evidence, files = [], []
    for item in queries:
        results = retrieval.search("tables", item["query"], limit=limit,
                                   mode=SearchMode.HYBRID, rerank=True)
        answer = _norm(item["answer"])
        evidence.append(next(
            (i for i, r in enumerate(results, 1)
             if Path(r.relative_path).name == item["source"] and answer in _norm(r.text)),
            None,
        ))
        files.append(next(
            (i for i, r in enumerate(results, 1)
             if Path(r.relative_path).name == item["source"]),
            None,
        ))
    n = max(1, len(queries))
    store.close()
    return {
        "evidence_hit@1": sum(r == 1 for r in evidence) / n,
        f"evidence_hit@{limit}": sum(r is not None for r in evidence) / n,
        "evidence_mrr": sum(1 / r for r in evidence if r) / n,
        "file_hit@1": sum(r == 1 for r in files) / n,
        f"file_hit@{limit}": sum(r is not None for r in files) / n,
    }


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.split("\n", 1)[0])
    ap.add_argument("--dataset", default=str(ROOT / "data" / "eval" / "ocr_eval_dataset"))
    ap.add_argument("--queries", default=None,
                    help="default: <dataset>/1_table_screenshots/qa_benchmark.draft.jsonl")
    ap.add_argument("--limit", type=int, default=5)
    ap.add_argument("--min-digits", type=int, default=3)
    args = ap.parse_args()

    dataset = Path(args.dataset)
    corpus = dataset / "1_table_screenshots"
    queries_path = Path(args.queries) if args.queries else corpus / "qa_benchmark.draft.jsonl"
    if not queries_path.exists():
        raise SystemExit(f"queries not found: {queries_path}")
    queries = _load_queries(queries_path, args.min_digits)
    if not queries:
        raise SystemExit("no usable queries (answers are placeholders or too short)")
    print(f"usable queries: {len(queries)}")

    settings = Settings()
    settings.indexing.parse_in_subprocess = False  # controlled, in-process A/B
    settings.ocr.enabled = True
    old = _run(settings, corpus, queries, "old", new=False, limit=args.limit)
    new = _run(settings, corpus, queries, "new", new=True, limit=args.limit)

    print("\nmetric                     old      new")
    for key in old:
        print(f"{key:<24}{old[key]:>7.3f}{new[key]:>9.3f}")


if __name__ == "__main__":
    main()
