"""Rebuild the 408 evaluation index and compare cold indexing and retrieval.

Uses fresh private directories; never touches the Web server's databases.
Run with the project venv: python scripts/bench_token_guard.py --out-dir data/eval/<new-run>
"""
from __future__ import annotations

import argparse
import gc
import json
import platform
import sqlite3
import sys
import threading
import time
from pathlib import Path

import psutil

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from eval_retrieval import _collection_name, _first_hit_rank  # noqa: E402

from knowmcp.app import App  # noqa: E402
from knowmcp.config import Settings  # noqa: E402
from knowmcp.embeddings.base import EmbeddingProvider  # noqa: E402
from knowmcp.embeddings.bge import BgeM3EmbeddingProvider  # noqa: E402
from knowmcp.vectorstore import SearchMode  # noqa: E402


def save(path, data):
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2, default=str), encoding="utf-8")


def metrics(ranks):
    n = len(ranks)
    return {"queries": n, **{f"hit@{k}": sum(r is not None and r <= k for r in ranks) / n
                             if n else None for k in (1, 5, 10)},
            "mrr@10": sum(1 / r for r in ranks if r is not None and r <= 10) / n if n else None}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out-dir", required=True)
    parser.add_argument("--corpus", default="408-main")
    parser.add_argument("--queries", default="scripts/eval_queries_408.json")
    parser.add_argument("--no-ocr", action="store_true")
    parser.add_argument("--ocr-cache", default="data/ocr_cache.db",
                        help="snapshot this OCR cache identically for each variant")
    parser.add_argument("--variants", default="1000_unguarded,480_unguarded,480_guarded")
    parser.add_argument("--tail-queries", help="reuse the same paired-tail probes from an earlier run")
    args = parser.parse_args()
    out = Path(args.out_dir).resolve()
    if out.exists():
        raise SystemExit("Use a new output directory to guarantee empty caches")
    out.mkdir(parents=True)
    cases = json.loads(Path(args.queries).read_text(encoding="utf-8"))
    base = Settings()
    base.embedding.provider = "sentence-transformers"
    base.embedding.model_name = "BAAI/bge-small-zh-v1.5"
    base.embedding.sparse = False
    base.embedding.dimension = 512
    base.embedding.num_threads = 8
    base.embedding.cache_size = 0
    base.embedding.preload = False
    base.store.backend = "sqlite"
    base.store.path = None
    base.store.keyword_search = False
    base.rerank.enabled = True
    base.rerank.provider = "lexical"
    base.ocr.enabled = not args.no_ocr
    base.indexing.low_priority = False
    base.indexing.max_workers = 4
    base.watch.enabled = False
    base.sync.enabled = False
    seed = None
    if base.ocr.enabled and Path(args.ocr_cache).is_file():
        seed = out / "ocr_seed.db"
        with sqlite3.connect(f"file:{Path(args.ocr_cache).resolve().as_posix()}?mode=ro", uri=True) as src:
            with sqlite3.connect(seed) as dest:
                src.backup(dest)
    save(out / "settings.json", {"embedding": base.embedding.model_dump(),
                                "indexing": base.indexing.model_dump(),
                                "rerank": base.rerank.model_dump(),
                                "ocr": base.ocr.model_dump(), "store": base.store.model_dump(),
                                "python": sys.version, "platform": platform.platform(),
                                "cpu_count": psutil.cpu_count(),
                                "ram_bytes": psutil.virtual_memory().total,
                                "corpus": str(Path(args.corpus).resolve()),
                                "queries": str(Path(args.queries).resolve()),
                                "ocr_cache_seed": str(seed) if seed else None,
                                "embedding_cache": "empty per variant",
                                "model_load_excluded_from_index_timing": True})
    original_split = BgeM3EmbeddingProvider.split_documents
    probes = (json.loads(Path(args.tail_queries).read_text(encoding="utf-8"))
              if args.tail_queries else None)
    reports = []
    variants = {"1000_unguarded": (1000, 166, False),
                "480_unguarded": (480, 80, False),
                "480_guarded": (480, 80, True),
                "480_166_guarded": (480, 166, True)}
    for label in args.variants.split(","):
        size, overlap, guard = variants[label]
        print(f"START {label}", flush=True)
        settings = base.model_copy(deep=True)
        settings.data_dir = out / label
        settings.indexing.chunk_size = size
        settings.indexing.chunk_overlap = overlap
        settings.data_dir.mkdir(parents=True)
        if seed:
            with sqlite3.connect(seed) as src, sqlite3.connect(settings.data_dir / "ocr_cache.db") as dest:
                src.backup(dest)
        guard_timings = []

        def timed_split(self, texts, *, overlap=0, timings=guard_timings):
            started = time.perf_counter()
            result = original_split(self, texts, overlap=overlap)
            timings.append(time.perf_counter() - started)
            return result

        BgeM3EmbeddingProvider.split_documents = (
            timed_split if guard else EmbeddingProvider.split_documents
        )
        app = App(settings)
        collection = _collection_name(settings)
        stop = threading.Event()
        samples = []
        proc = psutil.Process()

        def monitor(stop=stop, proc=proc, samples=samples):
            psutil.cpu_percent(None)
            while not stop.wait(0.2):
                rss = 0
                for child in [proc, *proc.children(recursive=True)]:
                    try:
                        rss += child.memory_info().rss
                    except psutil.Error:
                        pass
                samples.append({"rss_bytes": rss, "system_cpu_percent": psutil.cpu_percent(None)})

        try:
            t0 = time.perf_counter()
            app.embedding.embed_query("warmup")
            warmup = time.perf_counter() - t0
            thread = threading.Thread(target=monitor, daemon=True)
            thread.start()
            t0 = time.perf_counter()
            stats = app.pipeline.index_path(collection, args.corpus, force=True)
            elapsed = time.perf_counter() - t0
            stop.set()
            thread.join()
            print(f"INDEX {label}: {elapsed:.2f}s, {stats.files_indexed} files, "
                  f"{stats.chunks_written} chunks, {len(stats.errors)} errors", flush=True)
            inner = app.embedding
            while hasattr(inner, "inner"):
                inner = inner.inner
            model = inner._load_st()
            with sqlite3.connect(settings.vector_db_path) as conn:
                rows = conn.execute(
                    "SELECT id, source_path, text FROM chunks WHERE collection=? ORDER BY source_path, chunk_index",
                    (collection,),
                ).fetchall()
            texts = [row[2] for row in rows]
            counts = [len(ids) for ids in model.tokenizer(
                inner._prep(texts), add_special_tokens=True, truncation=False, padding=False
            )["input_ids"]]
            if probes is None:
                probes = [{"source": source, "query": text[-80:].strip(),
                           "original_chunk_id": cid,
                           "group": "over_limit" if count > model.max_seq_length else "within_limit"}
                          for (cid, source, text), count in zip(rows, counts, strict=True)
                          if len(text) >= 160]
                save(out / "paired_tail_queries.json", probes)
            latencies = []
            per_query = []
            # Three passes, query LRU disabled; report each pass rather than
            # treating repeated query measurements as independent quality cases.
            for repetition in range(3):
                ranks = []
                timings = []
                for case in cases:
                    t0 = time.perf_counter()
                    results = app.retrieval.search(collection, case["query"], limit=10,
                                                   mode=SearchMode.HYBRID, rerank=True)
                    timings.append((time.perf_counter() - t0) * 1000)
                    rank = _first_hit_rank(results, case)
                    ranks.append(rank)
                    if repetition == 0:
                        per_query.append({"query": case["query"], "rank": rank,
                                          "top1_file": results[0].relative_path if results else None})
                ordered = sorted(timings)
                latencies.append({"pass": repetition + 1, "mean_ms": sum(timings) / len(timings),
                                  "p50_ms": ordered[len(ordered) // 2],
                                  "p95_ms": ordered[int((len(ordered) - 1) * 0.95)]})
            quality = metrics([q["rank"] for q in per_query])
            print(f"QUALITY {label}: {quality}", flush=True)
            tail_results = []
            for i, probe in enumerate(probes):
                results = app.retrieval.search(collection, probe["query"], limit=10,
                                               mode=SearchMode.HYBRID, rerank=True)
                # A hit needs both the original source and the complete tail
                # evidence, not an ID that necessarily changes after rechunking.
                evidence = "".join(probe["query"].split())
                rank = next((j for j, result in enumerate(results, 1)
                             if result.source_path == probe["source"]
                             and evidence in "".join(result.text.split())), None)
                tail_results.append({"probe": i, "rank": rank, "group": probe["group"]})
            tail = {group: metrics([q["rank"] for q in tail_results if q["group"] == group])
                    for group in ("over_limit", "within_limit")}
            disk = {p.name: p.stat().st_size for p in settings.data_dir.iterdir() if p.is_file()}
            matrix = app.store._matrix(collection)
            report = {"variant": label, "chunk_size": size, "overlap": overlap, "guard": guard,
                      "collection": collection, "model_warmup_seconds": warmup,
                      "index_seconds": elapsed, "index_stats": stats.model_dump(mode="json"),
                      "peak_tree_rss_mb": max((s["rss_bytes"] for s in samples), default=0) / 1e6,
                      "system_cpu_avg": sum(s["system_cpu_percent"] for s in samples) / max(1, len(samples)),
                      "chunks": len(rows), "over_limit_chunks": sum(c > model.max_seq_length for c in counts),
                      "guard_check_seconds": sum(guard_timings), "guard_check_calls": len(guard_timings),
                      "matrix_capacity_rows": len(matrix.rowids),
                      "matrix_dense_bytes": matrix.vectors.nbytes,
                      "max_tokens": max(counts, default=0), "quality": quality,
                      "latency": latencies, "paired_tail": tail, "per_query": per_query,
                      "tail_results": tail_results, "disk_bytes": disk}
            save(out / f"{label}.json", report)
            reports.append(report)
            save(out / "report.json", reports)
            print(f"DONE {label}: tails={tail}", flush=True)
            if stats.errors:
                raise RuntimeError(f"Index errors: {stats.errors}")
        finally:
            stop.set()
            app.close()
            BgeM3EmbeddingProvider.split_documents = original_split
        del app, inner, model
        gc.collect()
    print(f"REPORT {out / 'report.json'}", flush=True)


if __name__ == "__main__":
    main()
