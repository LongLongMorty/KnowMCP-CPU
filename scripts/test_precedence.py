#!/usr/bin/env python3
"""Test precedence extraction on conflict_cases dataset."""
from __future__ import annotations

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
from knowmcp.vectorstore import SqliteVectorStore


def main():
    sys.stdout.reconfigure(encoding="utf-8")
    settings = Settings()
    with tempfile.TemporaryDirectory() as td:
        store = SqliteVectorStore(Path(td) / "test.db")
        state = IndexState(Path(td) / "state.db")
        emb = build_embedding_provider(settings.embedding)
        pipe = IndexPipeline(settings, emb, store, state)

        print("Indexing conflict_cases...")
        stats = pipe.index_path("conflict", ROOT / "data/conflict_cases")
        print(f"Indexed {stats.chunks_written} chunks, {stats.files_indexed} files\n")

        # Test retrieval with precedence
        retr = RetrievalService(
            emb, store,
            reranker=build_reranker(settings.rerank),
            candidate_multiplier=settings.rerank.candidate_multiplier,
        )
        query = "集团员工国内差旅一线城市住宿标准"
        print(f"Query: {query}")
        results = retr.search("conflict", query, limit=3)

        for i, r in enumerate(results[:3], 1):
            prec = r.citation.get("precedence")
            date = prec.get("date_field_value") if prec else None
            types = prec.get("doc_type_keywords") if prec else None
            time_win = prec.get("time_window") if prec else None
            print(f"[{i}] {Path(r.source_path).name[:20]} "
                  f"date={date} types={types[:2] if types else None} tw={time_win}")

        store.close()
        state.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
