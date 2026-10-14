#!/usr/bin/env python3
"""Index a folder and record runtime resource usage (memory / CPU / phase times).

Usage:
    python scripts/bench_index_folder.py <path> [--collection bench] [--workers 4]
        [--threads 8] [--no-ocr]

Prints a summary: duration, files/chunks, parse vs embed phase time, peak RSS of
the whole process tree (parent + parse workers + OCR), and system CPU%.

It overrides worker/thread/OCR/sync settings, but model and other settings can
still come from .env. The default temp data directory is reused; specify a fresh
--data-dir for cold-cache measurements. Stage timing comes from the pipeline.
"""
from __future__ import annotations

import argparse
import os
import tempfile
import threading
import time
from pathlib import Path


def _tree_rss_mb(proc) -> float:
    rss = 0
    for p in [proc, *proc.children(recursive=True)]:
        try:
            rss += p.memory_info().rss
        except Exception:  # noqa: BLE001
            pass
    return rss / 1e6


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n", 1)[0])
    ap.add_argument("path")
    ap.add_argument("--collection", default="bench")
    ap.add_argument("--data-dir", default="")
    ap.add_argument("--workers", type=int, default=4)
    ap.add_argument("--threads", type=int, default=8)
    ap.add_argument("--no-ocr", action="store_true")
    ap.add_argument("--sample-seconds", type=float, default=0.5)
    args = ap.parse_args()

    data_dir = args.data_dir or str(Path(tempfile.gettempdir()) / "knowmcp_bench")
    os.environ.update(
        {
            "KNOWMCP_DATA_DIR": data_dir,
            "KNOWMCP_INDEXING__MAX_WORKERS": str(args.workers),
            "KNOWMCP_EMBEDDING__N_THREADS": str(args.threads),
            "KNOWMCP_EMBEDDING__NUM_THREADS": str(args.threads),
            "KNOWMCP_INDEXING__LOW_PRIORITY": "false",
            "KNOWMCP_SYNC__ENABLED": "false",
            "KNOWMCP_WATCH__ENABLED": "false",
            "KNOWMCP_OCR__ENABLED": "false" if args.no_ocr else "true",
        }
    )

    import psutil

    from knowmcp.app import get_app

    app = get_app()
    proc = psutil.Process()
    app.embedding.embed_query("warmup")  # load model before timing

    peak_rss = 0.0
    cpu_samples: list[float] = []
    worker_peak = 0
    stop = threading.Event()

    def monitor() -> None:
        nonlocal peak_rss, worker_peak
        psutil.cpu_percent(None)  # prime
        while not stop.wait(args.sample_seconds):
            peak_rss = max(peak_rss, _tree_rss_mb(proc))
            cpu_samples.append(psutil.cpu_percent(None))
            try:
                worker_peak = max(worker_peak, len(proc.children(recursive=True)))
            except Exception:  # noqa: BLE001
                pass

    phase_first: dict[str, float] = {}
    phase_last: dict[str, float] = {}

    def progress(done: int, total: int, phase: str) -> None:
        now = time.perf_counter()
        phase_first.setdefault(phase, now)
        phase_last[phase] = now

    t = threading.Thread(target=monitor, daemon=True)
    t.start()
    started = time.perf_counter()
    stats = app.pipeline.index_path(
        args.collection, args.path, force=True, progress=progress
    )
    elapsed = time.perf_counter() - started
    stop.set()

    print(f"\npath          : {args.path}")
    print(f"data_dir      : {data_dir}")
    print(f"workers/threads/ocr : {args.workers} / {args.threads} / {not args.no_ocr}")
    print(f"scanned/indexed     : {stats.files_scanned} / {stats.files_indexed} "
          f"(skipped {stats.files_skipped}, errors {len(stats.errors)})")
    print(f"chunks        : {stats.chunks_written}")
    print(f"elapsed       : {elapsed:.1f} s  ({stats.chunks_written / max(elapsed, 1e-9):.1f} chunks/s)")
    for phase, duration in stats.phase_seconds.items():
        print(f"  {phase:12s}: {duration:.1f} s   (measured stage wall time)")
    for phase in ("parse", "embed"):
        if phase in phase_first:
            print(f"  {phase:5s} loop  : {phase_last[phase] - phase_first[phase]:.1f} s")
    print(f"peak tree RSS : {peak_rss:.0f} MB   (parent + {worker_peak} children peak)")
    if cpu_samples:
        cpu_samples_sorted = sorted(cpu_samples)
        p95 = cpu_samples_sorted[int(len(cpu_samples_sorted) * 0.95) - 1]
        print(f"CPU% (system) : avg {sum(cpu_samples)/len(cpu_samples):.0f}%  "
              f"p95 {p95:.0f}%  peak {max(cpu_samples):.0f}%")
    for err in stats.errors[:8]:
        print("  !", err)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
