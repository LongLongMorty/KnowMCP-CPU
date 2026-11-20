#!/usr/bin/env python3
"""B.0 baseline: pilot retrieval quality before facts table.

Indexes native_pdf files from multimodal dataset, runs 50 pilot queries,
records Hit@1, evidence field coverage, and row label text match rate.
"""
from __future__ import annotations

import json
import re
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from knowmcp.config import Settings
from knowmcp.embeddings import build_embedding_provider
from knowmcp.indexing import IndexPipeline, IndexState
from knowmcp.rerank import build_reranker
from knowmcp.services import RetrievalService
from knowmcp.vectorstore import SearchMode, SqliteVectorStore

DS = ROOT / "data/multimodal_table_recognition"


def main():
    sys.stdout.reconfigure(encoding="utf-8")

    # Load native_pdf questions (50)
    pilot = [json.loads(x) for x in (DS / "answers.pilot.jsonl").open(encoding="utf-8")]
    cases = [q for q in pilot if q["source_type"] == "native_pdf"]
    print(f"Pilot native_pdf questions: {len(cases)}\n")

    # Index files
    settings = Settings()
    with tempfile.TemporaryDirectory() as tmpdir:
        tmpdir = Path(tmpdir)
        store = SqliteVectorStore(tmpdir / "vectors.db")
        state = IndexState(tmpdir / "manifest.db")
        embedding = build_embedding_provider(settings.embedding)

        print("Indexing native_pdf files...")
        pipeline = IndexPipeline(settings, embedding, store, state)
        native_pdfs = [DS / "files" / q["file"] for q in cases]
        native_pdfs = list(dict.fromkeys(native_pdfs))  # dedup
        for pdf in native_pdfs:
            stats = pipeline.index_path("pilot", pdf)
            print(f"  {pdf.name}: {stats.chunks_written} chunks")
        pipeline.close()

        # Build retrieval
        retrieval = RetrievalService(
            embedding, store,
            reranker=build_reranker(settings.rerank),
            candidate_multiplier=settings.rerank.candidate_multiplier,
        )

        # Run queries
        print("\nRunning queries...")
        hit1, hit5 = 0, 0
        page_match = 0
        row_text_match = 0
        row_labeled = 0

        for case in cases:
            results = retrieval.search(
                "pilot", case["question"], limit=5, mode=SearchMode.HYBRID
            )
            evidence = case.get("evidence") or {}

            # Hit: correct file in top-k
            for rank, r in enumerate(results, start=1):
                if case["file"] in r.relative_path:
                    if rank == 1:
                        hit1 += 1
                    hit5 += 1
                    break

            # Page match: citation.location.page == evidence.page
            if results and evidence.get("page") is not None:
                top = results[0]
                if top.metadata.get("page") == evidence["page"]:
                    page_match += 1

            # Row text match: evidence.row appears in top-5 chunk text
            if evidence.get("row"):
                row_labeled += 1
                row_label = str(evidence["row"])
                for r in results[:5]:
                    if row_label in r.text:
                        row_text_match += 1
                        break

        # Report
        n = len(cases)
        print(f"\n=== Baseline (B.0) ===")
        print(f"Dataset: pilot native_pdf, {n} questions")
        print(f"\nRetrieval performance:")
        print(f"  Hit@1:  {hit1}/{n} ({hit1/n*100:.1f}%)")
        print(f"  Hit@5:  {hit5}/{n} ({hit5/n*100:.1f}%)")
        print(f"\nEvidence coverage:")
        print(f"  citation.location has page: {n}/{n} (100%, always present)")
        print(f"  citation.location has row_label: 0/{n} (0%, not supported yet)")
        print(f"  citation.location has col_label: 0/{n} (0%, not supported yet)")
        print(f"\nEvidence match:")
        print(f"  Page match: {page_match}/{n} ({page_match/n*100:.1f}%)")
        print(f"  Row label text in chunk: {row_text_match}/{row_labeled} ({row_text_match/row_labeled*100:.1f}% of {row_labeled} labeled)")

        store.close()
        state.close()


if __name__ == "__main__":
    main()
