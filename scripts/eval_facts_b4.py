#!/usr/bin/env python3
"""B.4: Facts table evaluation - Row label coverage vs vector baseline.

Reproduces the 25.7% baseline from scripts/eval_pilot_baseline.py, then
compares against facts lookup to measure row label coverage improvement.
"""
from __future__ import annotations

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
from knowmcp.services import FactsService, RetrievalService
from knowmcp.vectorstore import SearchMode, SqliteVectorStore
from knowmcp.vectorstore.sqlite_store import _label_key

DS = ROOT / "data/multimodal_table_recognition"


def decompose_label(label: str) -> list[str]:
    """Split composite label like '合计/期末/坏账准备' or '公司名称=OpenAI' into parts."""
    parts = []
    # Split by "/" (hierarchy separator)
    for seg in label.split("/"):
        # Split by "=" (key-value)
        parts.extend(s.strip() for s in seg.split("=") if s.strip())
    return parts


def main():
    sys.stdout.reconfigure(encoding="utf-8")

    # Load pilot native_pdf questions (50, of which 35 have row labels)
    pilot = [json.loads(x) for x in (DS / "answers.pilot.jsonl").open(encoding="utf-8")]
    cases = [q for q in pilot if q["source_type"] == "native_pdf"]
    cases_with_row = [q for q in cases if q.get("evidence", {}).get("row")]
    print(f"=== B.4 Facts Table Evaluation ===\n")
    print(f"Pilot native_pdf questions: {len(cases)}")
    print(f"Questions with row labels: {len(cases_with_row)}\n")

    # Index files
    settings = Settings()
    with tempfile.TemporaryDirectory() as tmpdir:
        tmpdir = Path(tmpdir)
        store = SqliteVectorStore(tmpdir / "vectors.db")
        state = IndexState(tmpdir / "manifest.db")
        embedding = build_embedding_provider(settings.embedding)
        facts_service = FactsService(store)

        print("Indexing native_pdf files...\n")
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
        print("\n--- Vector Search Baseline ---\n")
        vector_row_hits = 0
        facts_row_hits = 0
        facts_strict_hits = 0  # All parts match + correct file
        results_detail = []

        for case in cases_with_row:
            q_id = case["id"]
            query = case["question"]
            target_file = case["file"]
            target_row = str(case["evidence"]["row"])

            # Method 1: Vector search (baseline from B.0)
            vector_results = retrieval.search(
                "pilot", query, limit=5, mode=SearchMode.HYBRID
            )
            vector_has_row = any(target_row in r.text for r in vector_results)

            # Method 2: Facts lookup (original: direct row match)
            facts_results = facts_service.lookup(
                collection="pilot",
                row=target_row,
                col="",
                limit=5,
            )
            facts_has_row = len(facts_results) > 0

            # Method 3: Facts strict (decomposed + file match)
            parts = decompose_label(target_row)
            facts_strict = False
            if parts:
                # Query with first part, check all parts and file
                candidates = facts_service.lookup(
                    collection="pilot",
                    row=parts[0],
                    col="",
                    limit=20,
                )
                # Match: all parts appear in row/col labels (normalized), correct file
                for fact in candidates:
                    cite = fact["citation"]
                    if target_file not in cite["source_path"]:
                        continue
                    row_key = _label_key(cite["row_label"] or "")
                    col_key = _label_key(cite["col_label"] or "")
                    combined = row_key + col_key
                    if all(_label_key(p) in combined for p in parts):
                        facts_strict = True
                        break

            if vector_has_row:
                vector_row_hits += 1
            if facts_has_row:
                facts_row_hits += 1
            if facts_strict:
                facts_strict_hits += 1

            results_detail.append({
                "id": q_id,
                "query": query,
                "target_file": target_file,
                "target_row": target_row,
                "vector_hit": vector_has_row,
                "facts_hit": facts_has_row,
                "facts_strict_hit": facts_strict,
            })

            # Progress indicator
            status = "✅" if facts_strict else ("⚠️ " if vector_has_row else "❌")
            label_short = target_row[:30] + "..." if len(target_row) > 30 else target_row
            print(f"{status} Q{q_id:03d}: row='{label_short}' | vec={vector_has_row} facts={facts_has_row} strict={facts_strict}")

        # Summary
        total = len(cases_with_row)
        print(f"\n{'='*60}")
        print("SUMMARY")
        print(f"{'='*60}")
        print(f"Total questions with row labels: {total}\n")
        print(f"Baseline (vector search top-5):")
        print(f"  Row text coverage: {vector_row_hits}/{total} ({vector_row_hits/total*100:.1f}%)")
        print(f"\nWith facts lookup (original):")
        print(f"  Row label coverage: {facts_row_hits}/{total} ({facts_row_hits/total*100:.1f}%)")
        print(f"  Improvement: {facts_row_hits - vector_row_hits:+d} ({(facts_row_hits-vector_row_hits)/total*100:+.1f}pp)")
        print(f"\nWith facts lookup (strict: decomposed + file match):")
        print(f"  Row label coverage: {facts_strict_hits}/{total} ({facts_strict_hits/total*100:.1f}%)")
        print(f"  Improvement: {facts_strict_hits - vector_row_hits:+d} ({(facts_strict_hits-vector_row_hits)/total*100:+.1f}pp)\n")

        # Baseline expectation check
        if abs(vector_row_hits / total - 0.257) < 0.05:
            print(f"✅ Vector baseline matches B.0 (25.7%)")
        else:
            print(f"⚠️  Vector baseline differs from B.0 ({vector_row_hits}/{total} vs 9/35)")

        if facts_strict_hits >= total * 0.7:
            print(f"✅ Facts coverage ≥70% target ({facts_strict_hits}/{total})")
        else:
            print(f"⚠️  Facts coverage <70% target ({facts_strict_hits}/{total})")

        # Save detailed results
        output_path = ROOT / "data/eval/facts_b4_results.json"
        output_path.parent.mkdir(parents=True, exist_ok=True)
        with output_path.open("w", encoding="utf-8") as f:
            json.dump({
                "questions_total": len(cases),
                "questions_with_row": total,
                "vector_coverage": vector_row_hits,
                "facts_coverage_original": facts_row_hits,
                "facts_coverage_strict": facts_strict_hits,
                "improvement_original": facts_row_hits - vector_row_hits,
                "improvement_strict": facts_strict_hits - vector_row_hits,
                "improvement_pp_strict": (facts_strict_hits - vector_row_hits) / total * 100,
                "results": results_detail,
            }, f, ensure_ascii=False, indent=2)
        print(f"\n📄 Detailed results saved to: {output_path}")

        store.close()
        state.close()


if __name__ == "__main__":
    main()
