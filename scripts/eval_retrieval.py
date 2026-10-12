#!/usr/bin/env python3
"""Retrieval quality baseline: recall@k / MRR over a labeled query set.

Indexes data/corpus into a private store under data/eval (SQLite vectors.db or
embedded Qdrant, never the server's store) with the settings from .env, then runs every query through
the real RetrievalService and reports per-variant metrics.

Usage:
    python scripts/eval_retrieval.py                       # current .env settings
    python scripts/eval_retrieval.py --prompts auto,none   # compare query prompts
    python scripts/eval_retrieval.py --mode dense --no-rerank --out eval.json

A hit is the first result whose relative path contains the case's "file" and,
when "text" is given, whose chunk text contains one of those snippets
(whitespace-insensitive). Unchanged corpora are not re-embedded between runs.
"""
from __future__ import annotations

import argparse
import gc
import hashlib
import json
import re
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from knowmcp.config import Settings  # noqa: E402
from knowmcp.embeddings import build_embedding_provider  # noqa: E402
from knowmcp.indexing import IndexPipeline, IndexState  # noqa: E402
from knowmcp.rerank import NoopReranker, build_reranker  # noqa: E402
from knowmcp.services import RetrievalService  # noqa: E402
from knowmcp.vectorstore import QdrantVectorStore, SearchMode, SqliteVectorStore  # noqa: E402

_WS = re.compile(r"\s+")


def _squash(text: str) -> str:
    return _WS.sub("", text or "")


def _collection_name(settings: Settings) -> str:
    """One collection per (model, chunking, sparse) so runs never mix vectors."""
    e, i = settings.embedding, settings.indexing
    key = f"{e.provider}|{e.model_name}|{e.sparse}|{i.chunk_size}|{i.chunk_overlap}"
    return "eval_" + hashlib.sha1(key.encode("utf-8")).hexdigest()[:10]


def _first_hit_rank(results, case: dict) -> int | None:
    snippets = [_squash(s) for s in case.get("text", [])]
    for rank, result in enumerate(results, start=1):
        if case["file"] not in result.relative_path.replace("\\", "/"):
            continue
        if not snippets or any(s in _squash(result.text) for s in snippets):
            return rank
    return None


def _run_variant(settings, store, collection, cases, *, mode, rerank, limit):
    embedding = build_embedding_provider(settings.embedding)
    reranker = build_reranker(settings.rerank) if rerank else NoopReranker()
    multiplier = 1 if isinstance(reranker, NoopReranker) else settings.rerank.candidate_multiplier
    retrieval = RetrievalService(
        embedding, store, reranker=reranker, candidate_multiplier=multiplier
    )
    embedding.embed_query("warmup")  # keep model load out of the latency numbers

    ranks, per_query, elapsed = [], [], 0.0
    for case in cases:
        started = time.perf_counter()
        results = retrieval.search(
            collection, case["query"], limit=limit, mode=mode, rerank=rerank
        )
        elapsed += time.perf_counter() - started
        rank = _first_hit_rank(results, case)
        ranks.append(rank)
        top = results[0] if results else None
        per_query.append({
            "query": case["query"],
            "rank": rank,
            "top1_file": top.relative_path if top else None,
            "top1_text": _squash(top.text)[:60] if top else None,
        })

    n = len(cases)
    summary = {
        "hit@1": round(sum(1 for r in ranks if r == 1) / n, 3),
        "recall@5": round(sum(1 for r in ranks if r and r <= 5) / n, 3),
        "recall@10": round(sum(1 for r in ranks if r and r <= 10) / n, 3),
        "mrr@10": round(sum(1.0 / r for r in ranks if r and r <= 10) / n, 3),
        "ms_per_query": round(elapsed / n * 1000, 1),
        "query_prompt": embedding.health().get("query_prompt"),
    }
    del retrieval, embedding
    gc.collect()
    return summary, per_query


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.split("\n", 1)[0])
    ap.add_argument("--queries", default=str(ROOT / "scripts" / "eval_queries.json"))
    ap.add_argument("--corpus", default=None, help="default: <data_dir>/corpus")
    ap.add_argument("--mode", default="hybrid", choices=[m.value for m in SearchMode])
    ap.add_argument("--no-rerank", action="store_true")
    ap.add_argument("--limit", type=int, default=10)
    ap.add_argument(
        "--prompts",
        default=None,
        help="comma-separated QUERY_PROMPT_NAME values to compare, e.g. auto,none",
    )
    ap.add_argument("--rebuild", action="store_true", help="drop and re-index the eval collection")
    ap.add_argument("--backend", choices=["sqlite", "qdrant"], default=None,
                    help="default: KNOWMCP_STORE__BACKEND")
    ap.add_argument("--keyword", action="store_true",
                    help="sqlite only: fuse FTS5 keyword results in hybrid mode")
    ap.add_argument("--out", default=None, help="write full per-query report as JSON")
    args = ap.parse_args()

    settings = Settings()
    corpus = Path(args.corpus) if args.corpus else settings.corpus_dir
    cases = json.loads(Path(args.queries).read_text(encoding="utf-8"))
    eval_dir = settings.data_dir / "eval"
    eval_dir.mkdir(parents=True, exist_ok=True)

    # Private store + manifest per backend (a manifest shared across backends
    # would mark files as indexed in a store that is still empty); data_dir is
    # kept so the OCR cache is shared.
    backend = args.backend or settings.store.backend
    if backend == "qdrant":
        store = QdrantVectorStore(path=str(eval_dir / "qdrant"))
        state = IndexState(eval_dir / "manifest.db")
    else:
        store = SqliteVectorStore(
            eval_dir / "vectors.db",
            keyword_search=args.keyword or settings.store.keyword_search,
            rrf_k=settings.store.rrf_k,
        )
        state = IndexState(eval_dir / "manifest_sqlite.db")
    collection = _collection_name(settings)

    embedding = build_embedding_provider(settings.embedding)
    pipeline = IndexPipeline(settings, embedding, store, state)
    try:
        if args.rebuild:
            pipeline.delete_collection(collection)
        stats = pipeline.index_path(collection, corpus)
        print(
            f"index {collection}: scanned={stats.files_scanned} indexed={stats.files_indexed} "
            f"chunks={stats.chunks_written} ({stats.elapsed_seconds}s)",
            flush=True,
        )
        for error in stats.errors:
            print("  !", error, flush=True)
    finally:
        pipeline.close()
    del pipeline, embedding
    gc.collect()

    variants = [p.strip() for p in args.prompts.split(",")] if args.prompts else [None]
    report = []
    print(f"\nmodel={settings.embedding.model_name} mode={args.mode} "
          f"rerank={not args.no_rerank} queries={len(cases)}")
    print(f"{'variant':<22}{'hit@1':>8}{'R@5':>8}{'R@10':>8}{'MRR':>8}{'ms/q':>9}")
    for variant in variants:
        variant_settings = settings.model_copy(deep=True)
        variant_settings.embedding.cache_size = 0
        if variant is not None:
            variant_settings.embedding.query_prompt_name = variant
        label = variant or settings.embedding.query_prompt_name
        summary, per_query = _run_variant(
            variant_settings, store, collection, cases,
            mode=SearchMode(args.mode), rerank=not args.no_rerank, limit=args.limit,
        )
        print(f"{label:<22}{summary['hit@1']:>8}{summary['recall@5']:>8}"
              f"{summary['recall@10']:>8}{summary['mrr@10']:>8}{summary['ms_per_query']:>9}")
        report.append({"variant": label, **summary, "per_query": per_query})

    for entry in report:
        misses = [q for q in entry["per_query"] if not q["rank"] or q["rank"] > 1]
        if misses:
            print(f"\n[{entry['variant']}] not at rank 1:")
            for q in misses:
                print(f"  rank={q['rank']}  {q['query']}  -> {q['top1_file']}")

    if args.out:
        Path(args.out).write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
        print("\nwritten", args.out)
    state.close()
    store.close()


if __name__ == "__main__":
    main()
