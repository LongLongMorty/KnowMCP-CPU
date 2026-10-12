"""Vector store scale benchmark with synthetic 1024-d vectors (no model needed).

    python scripts/bench_store.py [--sizes 20000,100000] [--backend sqlite,qdrant]

Reports per backend and size: write cost per point, cold load time on reopen,
search latency (plain / with content-type filter / hybrid+keyword), the
per-file stale delete used on every re-index, and on-disk size.
"""

from __future__ import annotations

import argparse
import shutil
import sys
import tempfile
import time
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from knowmcp.models import Chunk, ContentType, SearchFilter  # noqa: E402
from knowmcp.vectorstore import QdrantVectorStore, SearchMode, SqliteVectorStore  # noqa: E402

DIM, PER_FILE, BATCH = 1024, 50, 32
WORDS = "消息队列 幂等 草鱼 基因组 实习 办公地点 耳语 语音 转换 retrieval index vector".split()


def open_store(backend: str, path: Path):
    if backend == "sqlite":
        return SqliteVectorStore(path / "v.db", keyword_search=True)
    return QdrantVectorStore(path=str(path / "q"))


def fill(store, n: int, rng) -> float:
    store.ensure_collection("b", dense_dim=DIM)
    started = time.perf_counter()
    for f in range(n // PER_FILE):
        source = f"dir{f % 20}/f{f}.md"
        chunks = [
            Chunk(
                id=Chunk.make_id("b", source, "h", i), collection="b", source_path=source,
                relative_path=source, chunk_index=i, file_hash="h",
                content_type=ContentType.MARKDOWN if f % 2 else ContentType.CODE,
                text=" ".join(rng.choice(WORDS, 40)) + f" doc{f} part{i}",
            )
            for i in range(PER_FILE)
        ]
        vectors = rng.standard_normal((PER_FILE, DIM), dtype=np.float32)
        for start in range(0, PER_FILE, BATCH):
            store.upsert(chunks[start : start + BATCH], vectors[start : start + BATCH])
        store.delete_stale_by_source("b", source, "h")  # what the pipeline does per file
    return (time.perf_counter() - started) / n


def timed(fn, repeat=5) -> float:
    fn()
    started = time.perf_counter()
    for _ in range(repeat):
        fn()
    return (time.perf_counter() - started) / repeat * 1000


def run(backend: str, n: int) -> None:
    rng = np.random.default_rng(0)
    work = Path(tempfile.mkdtemp(prefix=f"bench_{backend}_"))
    try:
        store = open_store(backend, work)
        write_ms = fill(store, n, rng) * 1000
        store.close()
        started = time.perf_counter()
        store = open_store(backend, work)
        q = rng.standard_normal(DIM).tolist()
        store.search("b", query_dense=q, query_sparse=None, limit=10, mode=SearchMode.DENSE)
        load_s = time.perf_counter() - started

        def search(**kw):
            return lambda: store.search("b", query_dense=q, query_sparse=None, limit=10, **kw)

        dense = timed(search(mode=SearchMode.DENSE))
        typed = timed(search(mode=SearchMode.DENSE,
                             search_filter=SearchFilter(content_types=[ContentType.CODE])))
        path = timed(search(mode=SearchMode.DENSE, search_filter=SearchFilter(path_prefix="dir3/")))
        hybrid = (timed(search(mode=SearchMode.HYBRID, query_text="草鱼基因组 retrieval"))
                  if backend == "sqlite" else float("nan"))
        stale = timed(lambda: store.delete_stale_by_source("b", "dir1/f1.md", "h"))
        store.close()
        size = sum(p.stat().st_size for p in work.rglob("*") if p.is_file()) / 1e6
        print(f"{backend:<7}{n:>8} | write {write_ms:5.2f} ms/pt | reopen+load {load_s:5.1f}s | "
              f"search {dense:6.1f} ms, +type {typed:6.1f}, +path {path:6.1f}, hybrid+kw {hybrid:6.1f} | "
              f"stale-del {stale:6.1f} ms | disk {size:5.0f} MB", flush=True)
    finally:
        shutil.rmtree(work, ignore_errors=True)


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--sizes", default="20000,100000")
    ap.add_argument("--backend", default="sqlite,qdrant")
    args = ap.parse_args()
    for n in (int(s) for s in args.sizes.split(",")):
        for backend in args.backend.split(","):
            run(backend, n)


if __name__ == "__main__":
    main()
