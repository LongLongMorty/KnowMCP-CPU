"""Does embedding batch shape matter? Same chunks, three batching strategies.

    python scripts/bench_batching.py [--corpus data/corpus]

A: current pipeline shape  - per file, slices of 32, re-sliced to 8 (priority sub-batch)
B: per file, slices of 32  - no sub-batching
C: global                  - all chunks sorted by length, batches of 32
Uses the raw model (no caches, no priority wrapper). OCR cache is reused for parsing.
"""

from __future__ import annotations

import argparse
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from knowmcp.config import Settings  # noqa: E402
from knowmcp.embeddings.hashing import HashingEmbeddingProvider  # noqa: E402
from knowmcp.indexing import IndexPipeline, IndexState  # noqa: E402
from knowmcp.vectorstore import QdrantVectorStore  # noqa: E402


def file_chunks(settings: Settings, corpus: Path) -> list[list[str]]:
    """Parse + chunk the corpus with the real pipeline, without embedding."""
    store = QdrantVectorStore(location=":memory:")
    state = IndexState(ROOT / "data" / "eval" / "bench_batching.db")
    pipeline = IndexPipeline(settings, HashingEmbeddingProvider(dimension=8), store, state)
    files = pipeline._discover(corpus, corpus, settings.indexing.include, settings.indexing.exclude)
    candidates = [c for c in (pipeline._prepare_file("b", f, None, True)[0] for f in files) if c]
    works, _ = pipeline._build_works("b", corpus, candidates)
    pipeline.close()
    state.close()
    (ROOT / "data" / "eval" / "bench_batching.db").unlink(missing_ok=True)
    return [[chunk.text for chunk in work.chunks] for work in works]


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--corpus", default=str(ROOT / "data" / "corpus"))
    args = ap.parse_args()

    settings = Settings()
    per_file = file_chunks(settings, Path(args.corpus))
    total = sum(len(f) for f in per_file)
    print(f"{len(per_file)} files, {total} chunks, model={settings.embedding.model_name}")

    from knowmcp.embeddings.bge import BgeM3EmbeddingProvider

    e = settings.embedding
    model = BgeM3EmbeddingProvider(
        model_name=e.model_name, device=e.device, batch_size=32, sparse=False,
        max_length=e.max_length, dimension=e.dimension, num_threads=e.num_threads,
    )
    model.embed_query("warmup")

    def run(label: str, batches: list[list[str]]) -> None:
        start = time.perf_counter()
        for batch in batches:
            model.embed_documents(batch)
        secs = time.perf_counter() - start
        print(f"{label:<44}{secs:7.1f}s  {secs / total:.3f}s/chunk  ({len(batches)} calls)")

    def slices(texts: list[str], n: int) -> list[list[str]]:
        return [texts[i : i + n] for i in range(0, len(texts), n)]

    a = [sub for f in per_file for b in slices(f, 32) for sub in slices(b, 8)]
    b = [b for f in per_file for b in slices(f, 32)]
    flat = sorted((t for f in per_file for t in f), key=len, reverse=True)
    c = slices(flat, 32)
    run("A current (per file, sub-batch 8)", a)
    run("B per file, batch 32", b)
    run("C global length-sorted, batch 32", c)


if __name__ == "__main__":
    main()
