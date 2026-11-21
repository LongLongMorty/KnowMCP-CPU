#!/usr/bin/env python3
"""B.4 citation coverage: check citation.location fields and page/col match."""

import json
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

PILOT_DIR = ROOT / "data/multimodal_table_recognition"
ANSWERS_FILE = PILOT_DIR / "answers.pilot.jsonl"


def main():
    sys.stdout.reconfigure(encoding="utf-8")

    # Load pilot questions with evidence
    answers = []
    with open(ANSWERS_FILE, encoding="utf-8") as f:
        for line in f:
            data = json.loads(line)
            if data.get("source_type") == "native_pdf" and data.get("evidence"):
                answers.append(data)

    print(f"=== B.4 Citation Coverage ===\n")
    print(f"Total questions with evidence: {len(answers)}\n")

    settings = Settings()
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmpdir:
        tmpdir = Path(tmpdir)
        store = SqliteVectorStore(tmpdir / "vectors.db")
        state = IndexState(tmpdir / "manifest.db")
        embedding = build_embedding_provider(settings.embedding)

        # Index native_pdf files
        print("Indexing native_pdf files...\n")
        pipeline = IndexPipeline(settings, embedding, store, state)
        native_pdfs = [PILOT_DIR / "files" / q["file"] for q in answers]
        native_pdfs = list(dict.fromkeys(native_pdfs))  # dedup
        for pdf in native_pdfs:
            stats_idx = pipeline.index_path("pilot", pdf)
            print(f"  {pdf.name}: {stats_idx.chunks_written} chunks")
        pipeline.close()

        # Build retrieval
        retrieval = RetrievalService(
            embedding, store,
            reranker=build_reranker(settings.rerank),
            candidate_multiplier=settings.rerank.candidate_multiplier,
        )

        # Track stats
        stats = {
            "total": len(answers),
            "has_page": 0,
            "has_table_index": 0,
            "has_row_labels": 0,
            "has_col_labels": 0,
            "page_match": 0,
            "col_match": 0,
            "hit1": 0,
            "hit5": 0,
        }

        for ans in answers:
            q_id = ans["id"]
            question = ans["question"]
            evidence = ans["evidence"]

            # Search
            results = retrieval.search(
                "pilot", question, limit=5, mode=SearchMode.HYBRID
            )

            if not results:
                continue

            files = [Path(r.source_path).name for r in results]
            if files[0] == ans["file"]:
                stats["hit1"] += 1
            if ans["file"] in files:
                stats["hit5"] += 1

            # Check top-1 citation
            top = results[0]
            cite = top.citation
            loc = cite.get("location", {})

            if loc:
                if loc.get("page") is not None:
                    stats["has_page"] += 1
                    if evidence.get("page") == loc.get("page"):
                        stats["page_match"] += 1

            # Check metadata for table_index, row_labels, col_labels
            meta = top.metadata or {}
            if "table_index" in meta:
                stats["has_table_index"] += 1
            if "row_labels" in meta:
                stats["has_row_labels"] += 1
            if "col_labels" in meta:
                stats["has_col_labels"] += 1

            # Col match (only 1 question has col in evidence)
            if evidence.get("col") and "col_labels" in meta:
                col_labels = meta["col_labels"]
                if evidence["col"] in col_labels:
                    stats["col_match"] += 1

        print("\n=== Retrieval Performance ===")
        print(f"Hit@1: {stats['hit1']}/{stats['total']} ({stats['hit1']*100/stats['total']:.1f}%)")
        print(f"Hit@5: {stats['hit5']}/{stats['total']} ({stats['hit5']*100/stats['total']:.1f}%)")

        print("\n=== Citation Field Coverage ===")
        print(f"citation.location.page: {stats['has_page']}/{stats['total']} ({stats['has_page']*100/stats['total']:.1f}%)")
        print(f"metadata.table_index: {stats['has_table_index']}/{stats['total']} ({stats['has_table_index']*100/stats['total']:.1f}%)")
        print(f"metadata.row_labels: {stats['has_row_labels']}/{stats['total']} ({stats['has_row_labels']*100/stats['total']:.1f}%)")
        print(f"metadata.col_labels: {stats['has_col_labels']}/{stats['total']} ({stats['has_col_labels']*100/stats['total']:.1f}%)")

        print("\n=== Match with Evidence ===")
        print(f"Page match (top-1): {stats['page_match']}/{stats['total']} ({stats['page_match']*100/stats['total']:.1f}%)")
        print(f"Col match: {stats['col_match']}/1 (only 1 question has col)")

        print("\n✅ Coverage analysis complete")


if __name__ == "__main__":
    main()

