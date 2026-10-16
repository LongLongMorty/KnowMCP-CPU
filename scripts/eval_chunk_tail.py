#!/usr/bin/env python3
"""Chunk-tail recall probe: is the END of a chunk still retrievable?

Builds a private eval index (never the server's store), then for sampled chunks
sends the chunk's *tail slice* as the query and checks whether that same chunk
comes back in the top-k (dense, no rerank). Chunks longer than the model's token
budget have their tail dropped at encode time, so comparing the tail-hit rate of
over-limit vs within-limit chunks quantifies the "answer at the chunk tail"
blind spot documented in docs/不足.md.

    python scripts/eval_chunk_tail.py --corpus 408-main
    python scripts/eval_chunk_tail.py --corpus data/corpus --limit 10 --sample 300
"""
from __future__ import annotations

import argparse
import gc
import hashlib
import logging
import sqlite3
import sys
from pathlib import Path

# Silence the tokenizer's "sequence longer than model maximum" warning: finding
# those over-long chunks is the point of this probe.
logging.getLogger("transformers").setLevel(logging.ERROR)

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from knowmcp.config import Settings  # noqa: E402
from knowmcp.embeddings import build_embedding_provider  # noqa: E402
from knowmcp.indexing import IndexPipeline, IndexState  # noqa: E402
from knowmcp.rerank import NoopReranker  # noqa: E402
from knowmcp.services import RetrievalService  # noqa: E402
from knowmcp.vectorstore import SearchMode, SqliteVectorStore  # noqa: E402


def _collection_name(settings: Settings) -> str:
    e, i = settings.embedding, settings.indexing
    key = f"{e.provider}|{e.model_name}|{e.sparse}|{i.chunk_size}|{i.chunk_overlap}"
    return "eval_" + hashlib.sha1(key.encode("utf-8")).hexdigest()[:10]


def _sample(items: list, n: int) -> list:
    if not n or len(items) <= n:
        return items
    step = len(items) / n
    return [items[int(i * step)] for i in range(n)]


def _probe(retrieval, collection, chunks, *, tail_chars, limit, mode) -> tuple[int, int]:
    hit1 = hitk = 0
    for chunk_id, text in chunks:
        query = text[-tail_chars:].strip()
        results = retrieval.search(collection, query, limit=limit, mode=mode, rerank=False)
        rank = next((i for i, r in enumerate(results, 1) if r.id == chunk_id), None)
        hit1 += rank == 1
        hitk += rank is not None
    return hit1, hitk


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.split("\n", 1)[0])
    ap.add_argument("--corpus", default=None, help="default: <data_dir>/corpus")
    ap.add_argument("--limit", type=int, default=10, help="top-k")
    ap.add_argument("--sample", type=int, default=200, help="max chunks probed per group")
    ap.add_argument("--tail-chars", type=int, default=80, help="query = last N chars")
    ap.add_argument("--rebuild", action="store_true", help="drop and re-index the eval collection")
    args = ap.parse_args()

    settings = Settings()
    corpus = Path(args.corpus) if args.corpus else settings.corpus_dir
    eval_dir = settings.data_dir / "eval"
    eval_dir.mkdir(parents=True, exist_ok=True)
    collection = _collection_name(settings)

    store = SqliteVectorStore(eval_dir / "vectors.db", keyword_search=settings.store.keyword_search)
    state = IndexState(eval_dir / "manifest_sqlite.db")
    embedding = build_embedding_provider(settings.embedding)
    pipeline = IndexPipeline(settings, embedding, store, state)
    try:
        if args.rebuild:
            pipeline.delete_collection(collection)
        stats = pipeline.index_path(collection, corpus)
        print(f"index {collection}: indexed={stats.files_indexed} chunks={stats.chunks_written} "
              f"({stats.elapsed_seconds}s)", flush=True)
    finally:
        pipeline.close()
        del pipeline, embedding
        gc.collect()

    from transformers import AutoTokenizer

    tokenizer = AutoTokenizer.from_pretrained(
        settings.embedding.model_name, local_files_only=settings.embedding.local_files_only
    )
    native = getattr(tokenizer, "model_max_length", None)
    limit_tokens = (
        min(settings.embedding.max_length, native)
        if native and native < 1_000_000
        else settings.embedding.max_length
    )

    conn = sqlite3.connect(f"file:{eval_dir / 'vectors.db'}?mode=ro", uri=True)
    try:
        rows = conn.execute(
            "SELECT id, text FROM chunks WHERE collection = ?", (collection,)
        ).fetchall()
    finally:
        conn.close()

    min_len = args.tail_chars * 2
    rows = [(cid, text) for cid, text in rows if text and len(text) >= min_len]
    encoded = tokenizer(
        [t for _, t in rows], add_special_tokens=True, truncation=False, padding=False
    )["input_ids"]
    counts = {rows[i][0]: len(encoded[i]) for i in range(len(rows))}
    over = [(cid, t) for cid, t in rows if counts[cid] > limit_tokens]
    within = [(cid, t) for cid, t in rows if counts[cid] <= limit_tokens]
    over, within = _sample(over, args.sample), _sample(within, args.sample)

    probe_settings = settings.model_copy(deep=True)
    probe_settings.embedding.cache_size = 0
    embedding = build_embedding_provider(probe_settings.embedding)
    retrieval = RetrievalService(embedding, store, reranker=NoopReranker())
    embedding.embed_query("warmup")

    print(f"\nmodel={settings.embedding.model_name} limit={limit_tokens} tokens "
          f"tail={args.tail_chars} chars top_k={args.limit}")
    print(f"{'group':<12}{'chunks':>8}{'hit@1':>9}{f'hit@{args.limit}':>9}")
    for label, group in (("over-limit", over), ("within-limit", within)):
        if not group:
            print(f"{label:<12}{0:>8}{'-':>9}{'-':>9}")
            continue
        hit1, hitk = _probe(retrieval, collection, group, tail_chars=args.tail_chars,
                            limit=args.limit, mode=SearchMode.DENSE)
        print(f"{label:<12}{len(group):>8}{hit1 / len(group):>9.3f}{hitk / len(group):>9.3f}")

    state.close()
    store.close()


if __name__ == "__main__":
    main()
