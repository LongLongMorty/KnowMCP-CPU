"""Where does indexing time go? Cold run (no OCR/embedding cache) on a folder.

    python scripts/profile_index.py [--corpus data/corpus] [--warm]

Indexes into a throwaway store under data/eval/profile and reports wall time for
the parse phase (incl. OCR) and the store phase (embedding vs store writes).
"""

from __future__ import annotations

import argparse
import shutil
import sys
import time
from collections import defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from knowmcp.config import Settings  # noqa: E402
from knowmcp.embeddings import build_embedding_provider  # noqa: E402
from knowmcp.indexing import IndexPipeline, IndexState  # noqa: E402
from knowmcp.vectorstore import QdrantVectorStore, SqliteVectorStore  # noqa: E402

totals: dict[str, float] = defaultdict(float)
counts: dict[str, int] = defaultdict(int)


def timed(obj, name: str, key: str) -> None:
    original = getattr(obj, name)

    def wrapper(*args, **kwargs):
        start = time.perf_counter()
        try:
            return original(*args, **kwargs)
        finally:
            totals[key] += time.perf_counter() - start
            counts[key] += 1

    setattr(obj, name, wrapper)


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--corpus", default=str(ROOT / "data" / "corpus"))
    ap.add_argument("--warm", action="store_true", help="keep OCR cache (embedding cache stays off)")
    args = ap.parse_args()

    base = Settings()
    work = ROOT / "data" / "eval" / "profile"
    shutil.rmtree(work, ignore_errors=True)
    work.mkdir(parents=True)
    settings = base.model_copy(deep=True)
    settings.embedding.disk_cache = False
    settings.embedding.cache_size = 0
    settings.ocr.cache_enabled = args.warm
    settings.data_dir = work if not args.warm else base.data_dir

    embedding = build_embedding_provider(settings.embedding)
    embedding.embed_query("warmup")  # keep model load out of the numbers
    if settings.store.backend == "qdrant":
        store = QdrantVectorStore(path=str(work / "qdrant"))
    else:
        store = SqliteVectorStore(work / "vectors.db")
    state = IndexState(work / "manifest.db")
    pipeline = IndexPipeline(settings, embedding, store, state)

    timed(pipeline, "_build_works", "parse phase (wall, parallel)")
    timed(pipeline, "_store_works", "store phase (wall, serial)")
    timed(embedding, "embed_documents_full", "  embedding forward")
    timed(store, "upsert", "  store upsert")
    timed(store, "delete_stale_by_source", "  store delete stale")
    if pipeline.ocr is not None:
        timed(pipeline.ocr, "image_to_text", "  OCR calls (sum across threads)")

    start = time.perf_counter()
    stats = pipeline.index_path("profile", Path(args.corpus), force=True)
    total = time.perf_counter() - start
    pipeline.close()
    state.close()
    store.close()

    print(f"files indexed={stats.files_indexed} chunks={stats.chunks_written} "
          f"errors={len(stats.errors)} max_workers={settings.indexing.max_workers} "
          f"ocr={'on' if settings.ocr.enabled else 'off'} model={settings.embedding.model_name}")
    print(f"{'total wall':<34}{total:8.1f}s  100%")
    for key, secs in totals.items():
        print(f"{key:<34}{secs:8.1f}s  {secs / total * 100:4.0f}%  (calls={counts[key]})")
    if stats.chunks_written:
        print(f"embedding: {totals['  embedding forward'] / stats.chunks_written:.2f}s/chunk")


if __name__ == "__main__":
    main()
