"""Measure a private corpus index and evidence-grounded retrieval queries."""
from __future__ import annotations

import argparse
import hashlib
import json
import platform
import sqlite3
import sys
import threading
import time
from collections import defaultdict
from importlib.metadata import PackageNotFoundError, version
from pathlib import Path

import psutil

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from knowmcp.app import App  # noqa: E402
from knowmcp.config import Settings  # noqa: E402
from knowmcp.models import SearchFilter  # noqa: E402
from knowmcp.vectorstore import SearchMode  # noqa: E402


def save(path, value):
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2, default=str), encoding="utf-8")


class Monitor:
    def __init__(self):
        self.phase = "startup"
        self.samples = []
        self.stop = threading.Event()
        self.proc = psutil.Process()
        self.started = time.perf_counter()
        self.seen = {}
        self.thread = threading.Thread(target=self.run, daemon=True)

    def sample(self):
        rss = 0
        children = self.proc.children(recursive=True)
        for proc in [self.proc, *children]:
            try:
                with proc.oneshot():
                    rss += proc.memory_info().rss
                    cpu = proc.cpu_times()
                    io = proc.io_counters()
                    self.seen[proc.pid] = (cpu.user + cpu.system, io.read_bytes, io.write_bytes)
            except psutil.Error:
                pass
        return {"seconds": time.perf_counter() - self.started, "phase": self.phase,
                "tree_rss_bytes": rss, "children": len(children),
                "tree_cpu_seconds": sum(x[0] for x in self.seen.values()),
                "read_bytes": sum(x[1] for x in self.seen.values()),
                "write_bytes": sum(x[2] for x in self.seen.values()),
                "system_cpu_percent": psutil.cpu_percent(None),
                "system_memory_percent": psutil.virtual_memory().percent}

    def run(self):
        psutil.cpu_percent(None)
        while not self.stop.is_set():
            self.samples.append(self.sample())
            self.stop.wait(0.2)

    def finish(self):
        self.stop.set()
        self.thread.join()
        self.samples.append(self.sample())
        summaries = {}
        for phase in dict.fromkeys(s["phase"] for s in self.samples):
            rows = [s for s in self.samples if s["phase"] == phase]
            summaries[phase] = {
                "samples": len(rows),
                "peak_tree_rss_mb": max(s["tree_rss_bytes"] for s in rows) / 1e6,
                "system_cpu_avg_percent": sum(s["system_cpu_percent"] for s in rows) / len(rows),
                "system_cpu_peak_percent": max(s["system_cpu_percent"] for s in rows),
                "max_children": max(s["children"] for s in rows),
            }
            if len(rows) > 1:
                duration = rows[-1]["seconds"] - rows[0]["seconds"]
                cpu = rows[-1]["tree_cpu_seconds"] - rows[0]["tree_cpu_seconds"]
                summaries[phase].update(
                    sampled_cpu_seconds=cpu,
                    tree_cpu_normalized_percent=100 * cpu / duration / psutil.cpu_count(),
                    sampled_read_bytes=rows[-1]["read_bytes"] - rows[0]["read_bytes"],
                    sampled_write_bytes=rows[-1]["write_bytes"] - rows[0]["write_bytes"],
                )
        return summaries


def squash(text):
    return "".join(text.split())


def metrics(ranks):
    n = len(ranks)
    return {"queries": n, **{f"hit@{k}": sum(r is not None and r <= k for r in ranks) / n
                             if n else None for k in (1, 5, 10)},
            "mrr@10": sum(1 / r for r in ranks if r) / n if n else None}


def first_rank(results, case, strict):
    for rank, result in enumerate(results, 1):
        if Path(result.relative_path).name != case["file"]:
            continue
        if not strict:
            return rank
        if result.metadata.get("page") not in case["pages"]:
            continue
        if all(squash(piece) in squash(result.text) for piece in case["evidence"]):
            return rank
    return None


def run_queries(app, cases, *, scoped=False, source_root=None):
    measurements = []
    per_query = []
    for repeat in range(3):
        times = []
        for case in cases:
            started = time.perf_counter()
            results = app.retrieval.search("lenovo", case["query"], limit=10,
                                           mode=SearchMode.HYBRID, rerank=True,
                                           path_prefix=case["file"] if scoped else None,
                                           search_filter=(SearchFilter(sources=[str(source_root / case["file"])])
                                                          if source_root else None))
            times.append((time.perf_counter() - started) * 1000)
            if repeat == 0:
                per_query.append({"id": case["id"], "query": case["query"],
                                  "category": case["category"], "file": case["file"],
                                  "file_rank": first_rank(results, case, False),
                                  "evidence_rank": first_rank(results, case, True),
                                  "results": [r.model_dump(mode="json") for r in results]})
        ordered = sorted(times)
        measurements.append({"repeat": repeat + 1, "mean_ms": sum(times) / len(times),
                             "p50_ms": ordered[len(ordered) // 2],
                             "p95_ms": ordered[int((len(ordered) - 1) * 0.95)], "all_ms": times})
    groups = defaultdict(list)
    for q in per_query:
        groups[q["category"]].append(q["evidence_rank"])
    return {"file_metrics": metrics([q["file_rank"] for q in per_query]),
            "evidence_metrics": metrics([q["evidence_rank"] for q in per_query]),
            "by_category": {k: metrics(v) for k, v in groups.items()},
            "latency": measurements, "per_query": per_query}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--corpus", required=True)
    parser.add_argument("--out-dir", required=True)
    parser.add_argument("--phase", choices=["index", "query", "query-source", "warm"], required=True)
    parser.add_argument("--queries")
    parser.add_argument("--threads", type=int, default=8)
    parser.add_argument("--workers", type=int, default=4)
    args = parser.parse_args()
    out = Path(args.out_dir).resolve()
    out.mkdir(parents=True, exist_ok=True)
    data = out / "index"
    if args.phase == "index" and data.exists():
        raise SystemExit("Index directory must not exist for a cold run")
    if args.phase != "index" and not (data / "vectors.db").is_file():
        raise SystemExit("Run the index phase first")
    settings = Settings()
    settings.data_dir = data
    settings.store.path = None
    settings.store.backend = "sqlite"
    settings.embedding.provider = "sentence-transformers"
    settings.embedding.model_name = "BAAI/bge-small-zh-v1.5"
    settings.embedding.dimension = 512
    settings.embedding.sparse = False
    settings.embedding.num_threads = args.threads
    settings.embedding.cache_size = 0
    settings.embedding.preload = False
    settings.indexing.max_workers = args.workers
    settings.indexing.chunk_size = 480
    settings.indexing.chunk_overlap = 166
    settings.indexing.low_priority = False
    settings.ocr.enabled = True
    settings.sync.enabled = False
    settings.watch.enabled = False
    settings.rerank.enabled = True
    settings.rerank.provider = "lexical"
    monitor = Monitor()
    monitor.thread.start()
    app = None
    report = {}
    try:
        app = App(settings)
        monitor.phase = "model_load"
        started = time.perf_counter()
        app.embedding.embed_query("warmup")
        report["model_load_seconds"] = time.perf_counter() - started
        if args.phase == "index":
            save(out / "settings.json", {"embedding": settings.embedding.model_dump(),
                                        "indexing": settings.indexing.model_dump(),
                                        "ocr": settings.ocr.model_dump(),
                                        "store": settings.store.model_dump(),
                                        "retrieval": settings.retrieval.model_dump(),
                                        "rerank": settings.rerank.model_dump(),
                                        "platform": platform.platform(), "python": sys.version,
                                        "logical_cpus": psutil.cpu_count(),
                                        "ram_bytes": psutil.virtual_memory().total})
            monitor.phase = "index"

            def progress(done, total, phase):
                print(f"PROGRESS {phase} {done}/{total}", flush=True)

            started = time.perf_counter()
            stats = app.pipeline.index_path("lenovo", args.corpus, force=True, progress=progress)
            report.update(index_seconds=time.perf_counter() - started,
                          index_stats=stats.model_dump(mode="json"))
            monitor.phase = "validation"
            inner = app.embedding
            while hasattr(inner, "inner"):
                inner = inner.inner
            model = inner._load_st()
            with sqlite3.connect(settings.vector_db_path) as conn:
                rows = conn.execute("SELECT source_path,text,metadata FROM chunks WHERE collection='lenovo'").fetchall()
            counts = [len(ids) for ids in model.tokenizer(inner._prep([r[1] for r in rows]),
                      add_special_tokens=True, truncation=False, padding=False)["input_ids"]]
            per_file = defaultdict(lambda: {"chunks": 0, "pages": set(), "ocr_chunks": 0,
                                            "token_split_chunks": 0})
            for source, _text, raw in rows:
                metadata = json.loads(raw)
                item = per_file[Path(source).name]
                item["chunks"] += 1
                item["pages"].add(metadata.get("page"))
                item["ocr_chunks"] += bool(metadata.get("ocr"))
                item["token_split_chunks"] += "token_part" in metadata
            for item in per_file.values():
                item["pages"] = sorted(p for p in item["pages"] if p is not None)
            report.update(chunks=len(rows), over_limit_chunks=sum(n > model.max_seq_length for n in counts),
                          max_tokens=max(counts, default=0), per_file=dict(per_file))
            with sqlite3.connect(data / "ocr_cache.db") as conn:
                report["ocr_cache_entries"] = conn.execute("SELECT COUNT(*) FROM ocr_cache").fetchone()[0]
        elif args.phase == "warm":
            for name, force in (("incremental", False), ("warm_rebuild", True)):
                monitor.phase = name
                started = time.perf_counter()
                stats = app.pipeline.index_path("lenovo", args.corpus, force=force)
                report[name] = {"seconds": time.perf_counter() - started,
                                "stats": stats.model_dump(mode="json")}
        else:
            if not args.queries:
                raise ValueError("--queries is required for query phase")
            cases = json.loads(Path(args.queries).read_text(encoding="utf-8"))
            report["queries_sha256"] = hashlib.sha256(Path(args.queries).read_bytes()).hexdigest()
            monitor.phase = "store_load"
            started = time.perf_counter()
            app.store.warm()
            report["store_load_seconds"] = time.perf_counter() - started
            if args.phase == "query-source":
                monitor.phase = "query_source"
                report.update(run_queries(app, cases, source_root=Path(args.corpus).resolve()))
            else:
                monitor.phase = "query"
                report.update(run_queries(app, cases))
                monitor.phase = "query_scoped"
                report["scoped"] = run_queries(app, cases, scoped=True)
    finally:
        report["resources"] = monitor.finish()
        save(out / f"{args.phase}_resources.json", monitor.samples)
        if app is not None:
            app.close()
        report["disk_bytes"] = {p.name: p.stat().st_size for p in data.glob('*') if p.is_file()}
        save(out / f"{args.phase}_report.json", report)
    packages = {}
    for name in ("torch", "sentence-transformers", "transformers", "tokenizers", "numpy",
                 "pymupdf", "rapidocr-onnxruntime", "onnxruntime", "psutil"):
        try:
            packages[name] = version(name)
        except PackageNotFoundError:
            packages[name] = None
    save(out / "versions.json", packages)
    summary = {k: v for k, v in report.items() if k not in {"per_query", "scoped", "per_file", "latency"}}
    if "scoped" in report:
        summary["scoped_evidence_metrics"] = report["scoped"]["evidence_metrics"]
    print(json.dumps(summary, ensure_ascii=True), flush=True)
    if args.phase == "index" and report["index_stats"]["errors"]:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
