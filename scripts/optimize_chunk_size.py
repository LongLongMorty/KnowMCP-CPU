#!/usr/bin/env python3
"""Chunk size optimization: find the best balance between speed and quality.

Tests different chunk_size/overlap combinations and reports:
1. Indexing throughput (chunks/second)
2. Retrieval quality (hit@1, recall@5, MRR)
3. Storage overhead (total chunks)

Usage:
    python scripts/optimize_chunk_size.py
    python scripts/optimize_chunk_size.py --sizes 600,800,1000,1200,1500
"""

import argparse
import json
import shutil
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from knowmcp.config import IndexingSettings, QdrantSettings, Settings  # noqa: E402
from knowmcp.embeddings import build_embedding_provider  # noqa: E402
from knowmcp.indexing import IndexPipeline, IndexState  # noqa: E402
from knowmcp.rerank import NoopReranker  # noqa: E402
from knowmcp.services import RetrievalService  # noqa: E402
from knowmcp.vectorstore import QdrantVectorStore, SearchMode  # noqa: E402


def benchmark_chunk_config(chunk_size: int, chunk_overlap: int, corpus_dir: Path):
    """Run indexing + retrieval for one chunk configuration."""
    print(f"\n{'='*70}")
    print(f"Testing: chunk_size={chunk_size}, overlap={chunk_overlap}")
    print(f"{'='*70}")

    # Setup isolated environment
    eval_dir = ROOT / "data" / "eval_chunk_opt"
    eval_dir.mkdir(parents=True, exist_ok=True)
    store_path = eval_dir / f"qdrant_{chunk_size}_{chunk_overlap}"
    manifest_path = eval_dir / f"manifest_{chunk_size}_{chunk_overlap}.db"

    # Clean previous run
    if store_path.exists():
        shutil.rmtree(store_path)
    if manifest_path.exists():
        manifest_path.unlink()

    # Build settings
    base = Settings()
    settings = Settings(
        embedding=base.embedding.model_copy(
            update={
                "cache_size": 0,
                "disk_cache": False,
                "priority_scheduling": False,  # Pure indexing benchmark
            }
        ),
        indexing=IndexingSettings(
            chunk_size=chunk_size,
            chunk_overlap=chunk_overlap,
            batch_size=32,
            max_workers=4,
        ),
        qdrant=QdrantSettings(path=str(store_path)),
    )

    # Initialize components
    embedding = build_embedding_provider(settings.embedding)
    store = QdrantVectorStore(
        url=settings.qdrant.url,
        api_key=settings.qdrant.api_key,
        path=settings.qdrant.path,
        location=settings.qdrant.location,
    )
    state = IndexState(manifest_path, wal_mode=True)
    pipeline = IndexPipeline(settings, embedding, store, state)

    collection = "eval"

    # === INDEXING BENCHMARK ===
    print("\n[1/3] Indexing corpus...")
    start = time.perf_counter()
    stats = pipeline.index_path(collection, corpus_dir, force=True)
    index_time = time.perf_counter() - start

    chunks_per_sec = stats.chunks_written / index_time if index_time > 0 else 0

    print(f"  Files: {stats.files_indexed}")
    print(f"  Chunks: {stats.chunks_written}")
    print(f"  Time: {index_time:.1f}s")
    print(f"  Throughput: {chunks_per_sec:.2f} chunks/s")

    # === RETRIEVAL QUALITY ===
    print("\n[2/3] Evaluating retrieval quality...")

    # Load test queries
    queries_file = ROOT / "scripts" / "eval_queries.json"
    if not queries_file.exists():
        print("  Warning: eval_queries.json not found, skipping quality test")
        quality = None
    else:
        with open(queries_file, encoding="utf-8") as f:
            cases = json.load(f)

        retrieval = RetrievalService(embedding, store, reranker=NoopReranker())
        embedding.embed_query("warmup")

        ranks = []
        query_times = []
        for case in cases:
            start = time.perf_counter()
            results = retrieval.search(
                collection, case["query"], limit=10, mode=SearchMode.DENSE, rerank=False
            )
            query_times.append(time.perf_counter() - start)

            # Check if hit
            snippets = [s.replace(" ", "") for s in case.get("text", [])]
            rank = None
            for i, result in enumerate(results, start=1):
                if case["file"] in result.relative_path.replace("\\", "/"):
                    if not snippets or any(s in result.text.replace(" ", "") for s in snippets):
                        rank = i
                        break
            ranks.append(rank)

        n = len(cases)
        quality = {
            "hit@1": round(sum(1 for r in ranks if r == 1) / n, 3),
            "recall@5": round(sum(1 for r in ranks if r and r <= 5) / n, 3),
            "mrr": round(sum(1.0 / r for r in ranks if r) / n, 3),
            "avg_query_ms": round(sum(query_times) / n * 1000, 1),
        }

        print(f"  Hit@1: {quality['hit@1']:.3f}")
        print(f"  Recall@5: {quality['recall@5']:.3f}")
        print(f"  MRR: {quality['mrr']:.3f}")
        print(f"  Query latency: {quality['avg_query_ms']:.1f}ms")

    # === STORAGE ANALYSIS ===
    print("\n[3/3] Storage analysis...")
    try:
        info = store.info(collection)
        total_vectors = info.vectors_count if hasattr(info, 'vectors_count') else info.get('vectors_count', stats.chunks_written)
    except Exception:
        total_vectors = stats.chunks_written

    print(f"  Total chunks: {total_vectors}")
    print(f"  Avg chunks/file: {total_vectors / stats.files_indexed:.1f}")

    # Cleanup
    store.close()
    state.close()

    return {
        "chunk_size": chunk_size,
        "chunk_overlap": chunk_overlap,
        "indexing": {
            "files": stats.files_indexed,
            "chunks": stats.chunks_written,
            "time_seconds": round(index_time, 1),
            "chunks_per_second": round(chunks_per_sec, 2),
        },
        "quality": quality,
        "storage": {
            "total_chunks": total_vectors,
            "avg_chunks_per_file": round(total_vectors / stats.files_indexed, 1),
        },
    }


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "--sizes",
        default="600,800,1000,1200",
        help="Comma-separated chunk sizes to test",
    )
    parser.add_argument(
        "--corpus",
        default="data/corpus",
        help="Corpus directory to index",
    )
    parser.add_argument(
        "--out",
        default="chunk_optimization_results.json",
        help="Output JSON file",
    )
    args = parser.parse_args()

    corpus_dir = ROOT / args.corpus
    if not corpus_dir.exists():
        print(f"Error: Corpus directory not found: {corpus_dir}")
        return 1

    sizes = [int(s.strip()) for s in args.sizes.split(",")]

    print("="*70)
    print("Chunk Size Optimization Experiment")
    print("="*70)
    print(f"Corpus: {corpus_dir}")
    print(f"Sizes to test: {sizes}")
    print(f"Model: {Settings().embedding.model_name}")
    print(f"Sparse: {Settings().embedding.sparse}")

    results = []
    for size in sizes:
        # Use proportional overlap (typically 15-20% of chunk_size)
        overlap = max(100, size // 6)  # ~17%
        result = benchmark_chunk_config(size, overlap, corpus_dir)
        results.append(result)

    # Summary comparison
    print("\n" + "="*70)
    print("SUMMARY")
    print("="*70)
    print()

    # Table header
    print(f"{'Size':>6} {'Overlap':>7} | {'Speed':>8} | {'Hit@1':>6} {'R@5':>6} {'MRR':>6} | {'Chunks':>7} {'Ch/File':>8}")
    print("-" * 70)

    for r in results:
        idx = r["indexing"]
        qual = r["quality"] if r["quality"] else {}
        stor = r["storage"]
        print(
            f"{r['chunk_size']:>6} {r['chunk_overlap']:>7} | "
            f"{idx['chunks_per_second']:>6.2f}/s | "
            f"{qual.get('hit@1', 0):>6.3f} {qual.get('recall@5', 0):>6.3f} {qual.get('mrr', 0):>6.3f} | "
            f"{stor['total_chunks']:>7} {stor['avg_chunks_per_file']:>8.1f}"
        )

    # Save results
    out_path = ROOT / args.out
    with open(out_path, "w", encoding="utf-8") as f:
        json.dump(results, f, indent=2, ensure_ascii=False)
    print()
    print(f"Results saved to: {out_path}")

    # Recommendation
    print()
    print("="*70)
    print("RECOMMENDATION")
    print("="*70)

    if results and all(r["quality"] for r in results):
        # Find best balance (quality weighted 2x vs speed)
        scored = []
        for r in results:
            qual_score = (r["quality"]["hit@1"] + r["quality"]["recall@5"]) / 2
            speed_score = r["indexing"]["chunks_per_second"] / max(
                res["indexing"]["chunks_per_second"] for res in results
            )
            combined = qual_score * 0.67 + speed_score * 0.33
            scored.append((combined, r))

        scored.sort(reverse=True)
        best = scored[0][1]

        print(f"Best overall: chunk_size={best['chunk_size']}, overlap={best['chunk_overlap']}")
        print(f"  - Hit@1: {best['quality']['hit@1']:.3f}")
        print(f"  - Speed: {best['indexing']['chunks_per_second']:.2f} chunks/s")
        print(f"  - Storage: {best['storage']['total_chunks']} chunks")
        print()
        print("Update .env with:")
        print(f"  KNOWMCP_INDEXING__CHUNK_SIZE={best['chunk_size']}")
        print(f"  KNOWMCP_INDEXING__CHUNK_OVERLAP={best['chunk_overlap']}")
    else:
        print("Quality metrics unavailable. Choose based on speed vs storage tradeoff.")


if __name__ == "__main__":
    sys.exit(main() or 0)
