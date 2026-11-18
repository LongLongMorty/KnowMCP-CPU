"""One-shot benchmark for a target PC: cold index + query latency during and after it.

Uses the effective configuration (``.env`` + auto-sized workers/threads from
hardware.py), so the numbers reflect what a user of this machine gets. Writes
everything to a fresh directory and never touches ``data/``:

    python scripts/bench_laptop.py --corpus D:/docs/some-folder
    python scripts/bench_laptop.py --corpus 408-main --queries scripts/eval_queries_408.json

Send back ``<out>/report.json`` (and ``resources.json`` for the curves).
"""

from __future__ import annotations

import argparse
import json
import platform
import statistics
import sys
import threading
import time
from importlib.metadata import PackageNotFoundError, version
from pathlib import Path

import psutil

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from knowmcp.app import App  # noqa: E402
from knowmcp.config import Settings  # noqa: E402
from knowmcp.vectorstore import SearchMode  # noqa: E402

DEFAULT_QUERIES = ["主要内容是什么", "如何配置", "性能对比结果", "常见问题与解决方法",
                   "数据结构的定义", "年度收入与利润", "system architecture overview"]


class Monitor:
    """Sample process-tree RSS / CPU and system CPU / memory every 0.5s, by phase."""

    def __init__(self) -> None:
        self.phase = "startup"
        self.samples: list[dict] = []
        self._stop = threading.Event()
        self._proc = psutil.Process()
        self._cpu: dict[int, float] = {}
        self._t0 = time.perf_counter()
        self._thread = threading.Thread(target=self._run, daemon=True)

    def _sample(self) -> dict:
        rss = 0
        children = self._proc.children(recursive=True)
        for proc in [self._proc, *children]:
            try:
                with proc.oneshot():
                    rss += proc.memory_info().rss
                    times = proc.cpu_times()
                    self._cpu[proc.pid] = times.user + times.system
            except psutil.Error:
                pass
        return {"t": round(time.perf_counter() - self._t0, 2), "phase": self.phase,
                "tree_rss_mb": round(rss / 2**20, 1), "children": len(children),
                "tree_cpu_s": round(sum(self._cpu.values()), 2),
                "sys_cpu_pct": psutil.cpu_percent(None),
                "sys_mem_pct": psutil.virtual_memory().percent}

    def _run(self) -> None:
        psutil.cpu_percent(None)
        while not self._stop.wait(0.5):
            self.samples.append(self._sample())

    def start(self) -> None:
        self._thread.start()

    def summary(self) -> dict:
        self._stop.set()
        self._thread.join()
        self.samples.append(self._sample())
        out = {}
        for phase in dict.fromkeys(s["phase"] for s in self.samples):
            rows = [s for s in self.samples if s["phase"] == phase]
            span = rows[-1]["t"] - rows[0]["t"]
            cpu = rows[-1]["tree_cpu_s"] - rows[0]["tree_cpu_s"]
            out[phase] = {
                "seconds": round(span, 1),
                "peak_tree_rss_mb": max(s["tree_rss_mb"] for s in rows),
                "max_children": max(s["children"] for s in rows),
                "sys_cpu_avg_pct": round(statistics.mean(s["sys_cpu_pct"] for s in rows), 1),
                "sys_mem_peak_pct": max(s["sys_mem_pct"] for s in rows),
                "tree_cores_used": round(cpu / span, 2) if span > 0 else None,
            }
        return out


def latency(ms: list[float]) -> dict:
    if not ms:
        return {"n": 0}
    ordered = sorted(ms)
    return {"n": len(ms), "mean_ms": round(statistics.mean(ms), 1),
            "p50_ms": round(ordered[len(ordered) // 2], 1),
            "p95_ms": round(ordered[min(len(ordered) - 1, int(len(ordered) * 0.95))], 1),
            "max_ms": round(ordered[-1], 1)}


def search_ms(app: App, collection: str, query: str) -> float:
    started = time.perf_counter()
    app.retrieval.search(collection, query, limit=10, mode=SearchMode.HYBRID, rerank=True)
    return (time.perf_counter() - started) * 1000


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--corpus", required=True, help="folder to index (copied nowhere, read only)")
    ap.add_argument("--out", default=None, help="default: data/bench-laptop-<timestamp>")
    ap.add_argument("--queries", default=None, help="JSON list of {query: ...}; default: built-in")
    ap.add_argument("--interval", type=float, default=2.0, help="seconds between queries while indexing")
    args = ap.parse_args()

    corpus = Path(args.corpus).resolve()
    if not corpus.is_dir():
        raise SystemExit(f"corpus folder not found: {corpus}")
    out = Path(args.out or ROOT / "data" / f"bench-laptop-{time.strftime('%Y%m%d-%H%M%S')}").resolve()
    if out.exists() and any(out.iterdir()):
        raise SystemExit(f"{out} is not empty; a cold run needs a fresh directory")
    out.mkdir(parents=True, exist_ok=True)
    queries = DEFAULT_QUERIES
    if args.queries:
        queries = [q["query"] for q in json.loads(Path(args.queries).read_text(encoding="utf-8"))]

    settings = Settings()  # .env from the current directory, like the server
    settings.data_dir = out / "index"
    settings.data_dir.mkdir()
    settings.store.backend = "sqlite"
    settings.store.path = ""
    settings.embedding.cache_size = 0  # measure real query encoding, not LRU hits
    settings.embedding.preload = False
    settings.sync.enabled = False
    settings.watch.enabled = False
    collection = "bench"

    monitor = Monitor()
    monitor.start()
    report: dict = {"corpus": str(corpus), "platform": platform.platform(),
                    "processor": platform.processor(), "python": sys.version.split()[0]}
    app = None
    try:
        started = time.perf_counter()
        app = App(settings)
        report["resources"] = getattr(app, "resources", None)  # absent before hardware.py
        monitor.phase = "model_load"
        app.embedding.embed_query("warmup")
        report["startup_and_model_load_s"] = round(time.perf_counter() - started, 1)
        app.pipeline.ensure_collection(collection)

        during: list[float] = []
        stop = threading.Event()

        def query_loop() -> None:
            i = 0
            while not stop.wait(args.interval):
                during.append(search_ms(app, collection, queries[i % len(queries)]))
                i += 1

        def progress(done: int, total: int, phase: str) -> None:
            print(f"\r{phase:6s} {done}/{total}   ", end="", flush=True)

        monitor.phase = "index"
        loop = threading.Thread(target=query_loop, daemon=True)
        loop.start()
        started = time.perf_counter()
        stats = app.pipeline.index_path(collection, str(corpus), force=True, progress=progress)
        report["index_s"] = round(time.perf_counter() - started, 1)
        stop.set()
        loop.join()
        print()
        s = stats.model_dump(mode="json")
        report["index"] = {k: s.get(k) for k in ("files_scanned", "files_indexed", "files_skipped", "chunks_written",
                                                 "phase_seconds")}
        report["index"]["errors"] = s.get("errors", [])[:20]
        report["index"]["failed_files"] = len(s.get("failed_files") or [])
        report["query_during_index"] = latency(during)

        monitor.phase = "query_idle"
        idle = [search_ms(app, collection, q) for _ in range(3) for q in queries]
        report["query_idle"] = latency(idle)
        report["chunks_in_store"] = app.store.count(collection)
    finally:
        report["phases"] = monitor.summary()
        if app is not None:
            app.close()
        report["disk_mb"] = {p.name: round(p.stat().st_size / 2**20, 1)
                             for p in settings.data_dir.glob("*") if p.is_file()}
        versions = {}
        for name in ("torch", "sentence-transformers", "onnxruntime", "rapidocr-onnxruntime",
                     "pymupdf", "numpy", "psutil"):
            try:
                versions[name] = version(name)
            except PackageNotFoundError:
                versions[name] = None
        report["versions"] = versions
        (out / "report.json").write_text(json.dumps(report, ensure_ascii=False, indent=2),
                                         encoding="utf-8")
        (out / "resources.json").write_text(json.dumps(monitor.samples), encoding="utf-8")
    keys = ("resources", "startup_and_model_load_s", "index_s", "index", "query_during_index",
            "query_idle", "phases")
    print(json.dumps({k: report.get(k) for k in keys}, ensure_ascii=False, indent=2))
    print(f"\nreport: {out / 'report.json'}")


if __name__ == "__main__":
    main()
