#!/usr/bin/env python3
"""Measure stored chunk token lengths vs the embedding model's token budget.

``KNOWMCP_INDEXING__CHUNK_SIZE`` is counted in **characters**, but the model
limit is in **tokens**. A chunk longer than the model's ``max_seq_length`` is
silently truncated at encode time, so its tail is stored but never embedded and
cannot be recalled by semantic search. This read-only tool reports how big that
blind spot is for an existing collection.

    python scripts/measure_truncation.py --collection default
    python scripts/measure_truncation.py --collection eval_deadbeef --db data/eval/vectors.db
"""
from __future__ import annotations

import argparse
import logging
import sqlite3
import sys
from pathlib import Path

# The tokenizer warns "sequence longer than model maximum" for every over-limit
# chunk; that is exactly what this tool measures, so keep the output clean.
logging.getLogger("transformers").setLevel(logging.ERROR)

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from knowmcp.config import Settings  # noqa: E402


def _percentiles(values: list[int], quantiles: tuple[float, ...]) -> dict[float, int]:
    ordered = sorted(values)
    out = {}
    for q in quantiles:
        idx = min(len(ordered) - 1, round((len(ordered) - 1) * q))
        out[q] = ordered[idx]
    return out


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.split("\n", 1)[0])
    ap.add_argument("--collection", default="default")
    ap.add_argument("--db", default=None, help="vectors sqlite path (default: settings)")
    ap.add_argument("--model", default=None, help="HF model id (default: settings.embedding.model_name)")
    ap.add_argument("--limit", type=int, default=None, help="token limit (default: model/config)")
    ap.add_argument("--sample", type=int, default=0, help="sample N chunks (0 = all)")
    args = ap.parse_args()

    settings = Settings()
    db_path = Path(args.db) if args.db else Path(settings.vector_db_path)
    model_id = args.model or settings.embedding.model_name
    if not db_path.exists():
        print(f"no database: {db_path}", file=sys.stderr)
        raise SystemExit(1)

    conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
    try:
        texts = [row[0] for row in conn.execute(
            "SELECT text FROM chunks WHERE collection = ?", (args.collection,)
        )]
    finally:
        conn.close()
    if args.sample and len(texts) > args.sample:
        step = len(texts) / args.sample
        texts = [texts[int(i * step)] for i in range(args.sample)]
    if not texts:
        print(f"collection '{args.collection}' has no chunks in {db_path}")
        return

    from transformers import AutoTokenizer

    tokenizer = AutoTokenizer.from_pretrained(
        model_id, local_files_only=settings.embedding.local_files_only
    )
    limit = args.limit
    if limit is None:
        native = getattr(tokenizer, "model_max_length", None)
        configured = settings.embedding.max_length
        limit = min(configured, native) if native and native < 1_000_000 else configured

    counts = [len(ids) for ids in tokenizer(
        texts, add_special_tokens=True, truncation=False, padding=False
    )["input_ids"]]
    over = [c for c in counts if c > limit]
    pct = _percentiles(counts, (0.5, 0.9, 0.99))

    print(f"collection={args.collection}  model={model_id}  limit={limit} tokens")
    print(f"chunks={len(counts)}  avg={sum(counts) / len(counts):.1f}  "
          f"p50={pct[0.5]}  p90={pct[0.9]}  p99={pct[0.99]}  max={max(counts)}")
    print(f"over-limit: {len(over)} ({len(over) / len(counts) * 100:.1f}%) "
          f"-> these chunks lose their tail at encode time")
    if over:
        dropped = [c - limit for c in over]
        print(f"  dropped tokens: avg={sum(dropped) / len(dropped):.1f}  max={max(dropped)}  "
              f"total={sum(dropped)}")


if __name__ == "__main__":
    main()
