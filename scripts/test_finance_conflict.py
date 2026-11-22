#!/usr/bin/env python3
"""End-to-end test: precedence cues + clue_slots on conflict_cases."""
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
        store = SqliteVectorStore(Path(td) / "v.db")
        state = IndexState(Path(td) / "s.db")
        emb = build_embedding_provider(settings.embedding)
        pipe = IndexPipeline(settings, emb, store, state)
        print("Indexing conflict_cases...")
        stats = pipe.index_path("c", ROOT / "data/conflict_cases")
        print(f"Indexed {stats.chunks_written} chunks\n")

        for slots in (0, 1):
            retr = RetrievalService(
                emb, store,
                reranker=build_reranker(settings.rerank),
                candidate_multiplier=settings.rerank.candidate_multiplier,
                clue_slots=slots,
            )
            results = retr.search("c", "集团员工差旅住宿报销标准", limit=5)
            print(f"--- clue_slots={slots}")
            for r in results:
                prec = r.citation.get("precedence", {})
                date = prec.get("date_field_value")
                types = prec.get("doc_type_keywords", [])[:2]
                audit = prec.get("audit_cues", [])
                print(f"  {Path(r.source_path).name[:18]:18} "
                      f"matched_by={r.matched_by:12} date={date} "
                      f"types={types} audit={audit}")
            print()
        store.close()
        state.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
