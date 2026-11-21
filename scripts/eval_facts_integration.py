#!/usr/bin/env python3
"""B.4 alternative: facts integration test on complex_documents.

Tests facts extraction and lookup_facts on the target corpus (financial reports),
without requiring pilot question set with row/col ground truth.

Metrics:
- Facts extracted (count per file)
- lookup_facts recall for known row/col patterns
- Sample query latency
"""
from __future__ import annotations

import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from knowmcp.config import Settings
from knowmcp.embeddings import build_embedding_provider
from knowmcp.indexing import IndexPipeline, IndexState
from knowmcp.services import FactsService
from knowmcp.vectorstore import SqliteVectorStore


def main():
    sys.stdout.reconfigure(encoding="utf-8")

    # Index 4 financial report PDFs (BYD 2024 part1/2, CATL 2024 part1)
    docs_path = ROOT / "data/complex_documents/financial_reports"
    test_files = [
        docs_path / "annual_byd_2024_report_part1.pdf",
        docs_path / "annual_byd_2024_report_part2.pdf",
        docs_path / "annual_catl_2024_report_part1.pdf",
    ]

    print(f"=== Facts Integration Test ===\n")
    print(f"Corpus: {docs_path.name}")
    print(f"Files: {len(test_files)}\n")

    settings = Settings()
    with tempfile.TemporaryDirectory() as tmpdir:
        tmpdir = Path(tmpdir)
        store = SqliteVectorStore(tmpdir / "vectors.db", keyword_search=False)
        state = IndexState(tmpdir / "manifest.db")
        embedding = build_embedding_provider(settings.embedding)
        facts_service = FactsService(store)

        # Index
        print("Indexing...\n")
        pipeline = IndexPipeline(settings, embedding, store, state)
        stats_summary = []
        for pdf in test_files:
            if not pdf.exists():
                print(f"  ⚠️  {pdf.name} not found, skipping")
                continue
            stats = pipeline.index_path("test_collection", pdf)
            stats_summary.append((pdf.name, stats.chunks_written))
            print(f"  {pdf.name}: {stats.chunks_written} chunks")
        pipeline.close()

        # Count facts
        print("\n--- Facts Extracted ---\n")
        conn = store._conn
        facts_count = conn.execute("SELECT COUNT(*) FROM facts").fetchone()[0]
        pdf_table_chunks = conn.execute(
            "SELECT COUNT(*) FROM chunks WHERE json_extract(metadata,'$.kind')='pdf_table'"
        ).fetchone()[0]
        print(f"Total facts: {facts_count}")
        print(f"pdf_table chunks: {pdf_table_chunks}")
        if pdf_table_chunks > 0:
            print(f"Avg facts/table: {facts_count/pdf_table_chunks:.1f}\n")
        else:
            print("⚠️  No pdf_table chunks, facts extraction may have failed\n")

        # Sample facts
        print("--- Sample Facts (first 5) ---\n")
        rows = conn.execute(
            """
            SELECT f.row_label, f.col_label, f.value_text, c.relative_path, c.metadata ->> 'page'
            FROM facts f
            JOIN chunks c ON f.collection=c.collection AND f.chunk_id=c.id
            LIMIT 5
            """
        ).fetchall()
        for row_label, col_label, value_text, path, page in rows:
            print(f"  [{Path(path).name} p.{page}] {row_label} | {col_label} = {value_text[:50]}")

        # Test lookup_facts with known patterns
        print("\n\n--- lookup_facts Queries ---\n")
        test_queries = [
            ("营业收入", "2024", "Revenue 2024"),
            ("净利润", "2023", "Net profit 2023"),
            ("经营活动", "现金", "Operating cash flow"),
            ("资产总额", "期末", "Total assets end-of-period"),
            ("研发费用", "本期", "R&D expenses current period"),
        ]

        latencies = []
        for row_pattern, col_pattern, description in test_queries:
            start = time.perf_counter()
            results = facts_service.lookup(
                collection="test_collection",
                row=row_pattern,
                col=col_pattern,
                limit=5,
            )
            elapsed = time.perf_counter() - start
            latencies.append(elapsed)

            print(f"Query: {description}")
            print(f"  Pattern: row='{row_pattern}', col='{col_pattern}'")
            print(f"  Results: {len(results)}")
            print(f"  Latency: {elapsed*1000:.1f}ms")
            if results:
                top = results[0]
                cite = top["citation"]
                print(f"  Top-1: {cite['row_label']} | {cite['col_label']} = {top['value'][:60]}")
            print()

        # Summary
        print(f"{'='*60}")
        print("SUMMARY")
        print(f"{'='*60}")
        print(f"Files indexed: {len([s for s in stats_summary if s[1]>0])}/{len(test_files)}")
        print(f"Facts extracted: {facts_count}")
        print(f"Queries tested: {len(test_queries)}")
        print(f"Avg query latency: {sum(latencies)/len(latencies)*1000:.1f}ms")
        print(f"Max query latency: {max(latencies)*1000:.1f}ms\n")

        if facts_count > 0:
            print("✅ Facts extraction working")
        else:
            print("❌ FAILED: No facts extracted")

        hits = sum(1 for r in [facts_service.lookup("test_collection", *q[:2], limit=1) for q in test_queries] if r)
        if hits >= 3:
            print(f"✅ lookup_facts recall OK ({hits}/5 queries)")
        else:
            print(f"⚠️  lookup_facts recall low ({hits}/5 queries)")

        store.close()
        state.close()


if __name__ == "__main__":
    main()
