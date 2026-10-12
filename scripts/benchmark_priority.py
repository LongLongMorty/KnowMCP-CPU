"""Measure query latency while indexing runs, with/without priority scheduling.

Uses the real embedding model from .env (query/disk caches disabled), so the
numbers reflect actual CPU contention. Usage:

    python scripts/benchmark_priority.py [--chunks 160] [--sub-batch 8]
"""

from __future__ import annotations

import argparse
import statistics
import threading
import time

from knowmcp.config import get_settings
from knowmcp.embeddings import build_embedding_provider

_PARAGRAPH = (
    "本地优先的知识库检索服务把多源内容解析、分块、向量化后写入统一索引，"
    "供多个 agent 通过 MCP 协议检索片段。The pipeline parses, chunks and embeds "
    "documents on CPU, then serves hybrid retrieval over an embedded vector store. "
)


def _stats(values: list[float]) -> str:
    ms = sorted(v * 1000 for v in values)
    p95 = ms[min(len(ms) - 1, int(len(ms) * 0.95))]
    return f"mean {statistics.mean(ms):7.0f}ms  p50 {statistics.median(ms):7.0f}ms  p95 {p95:7.0f}ms  max {ms[-1]:7.0f}ms"


def run(priority: bool, chunks: int, sub_batch: int, gap: float) -> None:
    base = get_settings().embedding
    settings = base.model_copy(
        update={
            "priority_scheduling": priority,
            "index_sub_batch": sub_batch,
            "cache_size": 0,
            "disk_cache": False,
        }
    )
    provider = build_embedding_provider(settings)
    provider.embed_query("warmup")
    # Unique texts (~1000 chars, close to CHUNK_SIZE=1200) so nothing is cached.
    docs = [f"[{i}] " + _PARAGRAPH * 5 for i in range(chunks)]
    batch = get_settings().indexing.batch_size

    idle = []
    for i in range(5):
        start = time.perf_counter()
        provider.embed_query(f"混合检索是如何实现的 {i}")
        idle.append(time.perf_counter() - start)

    done = threading.Event()
    index_time = [0.0]

    def index() -> None:
        start = time.perf_counter()
        # Same call pattern as IndexPipeline._write_chunks.
        for offset in range(0, len(docs), batch):
            provider.embed_documents_full(docs[offset : offset + batch])
        index_time[0] = time.perf_counter() - start
        done.set()

    worker = threading.Thread(target=index)
    worker.start()
    time.sleep(1.0)
    busy = []
    i = 0
    while not done.is_set():
        start = time.perf_counter()
        provider.embed_query(f"索引期间的查询 {i}")
        busy.append(time.perf_counter() - start)
        i += 1
        time.sleep(gap)
    worker.join()

    label = "priority ON " if priority else "priority OFF"
    print(f"[{label}] idle query    : {_stats(idle)}")
    if busy:
        print(f"[{label}] during index  : {_stats(busy)}  (n={len(busy)})")
    print(f"[{label}] index {chunks} chunks: {index_time[0]:.1f}s ({chunks / index_time[0]:.2f} chunks/s)")


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--chunks", type=int, default=160)
    parser.add_argument("--sub-batch", type=int, default=8)
    parser.add_argument("--gap", type=float, default=0.5, help="seconds between queries")
    args = parser.parse_args()
    s = get_settings().embedding
    print(f"model={s.model_name} provider={s.provider} sparse={s.sparse} threads={s.num_threads}")
    run(False, args.chunks, args.sub_batch, args.gap)
    run(True, args.chunks, args.sub_batch, args.gap)


if __name__ == "__main__":
    main()
