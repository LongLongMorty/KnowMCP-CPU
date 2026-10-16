#!/usr/bin/env python3
"""Compare retrieval configurations: baseline vs BM25 fusion vs cross-encoder.

Runs 4 variants on the same query set and reports metrics side-by-side:
1. baseline: dense + lexical rerank (current default)
2. bm25-fusion: dense + BM25 keyword fusion (RRF) + lexical rerank
3. bm25-only: dense + BM25 fusion, no rerank
4. cross-encoder: dense + bge-reranker-v2-m3

Each variant rebuilds the index to ensure keyword_search setting is applied.
"""
import json
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
EVAL_SCRIPT = ROOT / "scripts" / "eval_retrieval.py"
QUERIES = ROOT / "scripts" / "eval_queries_408.json"
CORPUS = ROOT / "408-main"

VARIANTS = [
    {
        "name": "baseline",
        "desc": "dense + lexical",
        "env": {},
        "args": ["--mode", "dense", "--backend", "sqlite"],
    },
    {
        "name": "bm25-fusion",
        "desc": "BM25+dense RRF + lexical",
        "env": {},
        "args": ["--mode", "hybrid", "--keyword", "--backend", "sqlite"],
    },
    {
        "name": "bm25-only",
        "desc": "BM25+dense RRF (no rerank)",
        "env": {},
        "args": ["--mode", "hybrid", "--keyword", "--no-rerank", "--backend", "sqlite"],
    },
    {
        "name": "cross-encoder",
        "desc": "dense + bge-reranker-v2-m3",
        "env": {
            "KNOWMCP_RERANK__PROVIDER": "cross-encoder",
            "KNOWMCP_RERANK__MODEL_NAME": "BAAI/bge-reranker-v2-m3",
        },
        "args": ["--mode", "dense", "--backend", "sqlite"],
    },
]


def run_variant(variant: dict, rebuild: bool) -> dict:
    """Run eval_retrieval.py with the variant's settings, return summary."""
    env = {**subprocess.os.environ, **variant["env"]}
    out_file = Path(tempfile.gettempdir()) / f"eval_{variant['name']}.json"
    cmd = [
        sys.executable,
        str(EVAL_SCRIPT),
        "--queries", str(QUERIES),
        "--corpus", str(CORPUS),
        "--out", str(out_file),
        *variant["args"],
    ]
    if rebuild:
        cmd.append("--rebuild")

    print(f"\n{'='*70}")
    print(f"Running: {variant['name']} — {variant['desc']}")
    print(f"{'='*70}")
    result = subprocess.run(cmd, env=env, capture_output=False, text=True)
    if result.returncode != 0:
        print(f"ERROR: {variant['name']} failed (exit {result.returncode})")
        return {}

    if not out_file.exists():
        print(f"ERROR: {variant['name']} did not produce output")
        return {}

    data = json.loads(out_file.read_text(encoding="utf-8"))
    # eval_retrieval returns a list of variants; we only ran one
    return data[0] if data else {}


def main():
    if not QUERIES.exists():
        print(f"ERROR: query file not found: {QUERIES}")
        sys.exit(1)
    if not CORPUS.exists():
        print(f"ERROR: corpus not found: {CORPUS}")
        sys.exit(1)

    print(f"Corpus: {CORPUS}")
    print(f"Queries: {QUERIES} ({len(json.loads(QUERIES.read_text(encoding='utf-8')))} queries)")
    print("\nWill run 4 variants, each with --rebuild (cold index).")
    print("This will take several minutes. Press Ctrl+C to cancel.")

    results = []
    for i, variant in enumerate(VARIANTS, 1):
        summary = run_variant(variant, rebuild=True)
        if summary:
            results.append({"name": variant["name"], "desc": variant["desc"], **summary})

    print(f"\n{'='*70}")
    print("SUMMARY")
    print(f"{'='*70}")
    print(f"{'Variant':<25}{'Hit@1':>8}{'R@5':>8}{'R@10':>8}{'MRR':>8}{'ms/q':>9}")
    for r in results:
        print(f"{r['name']:<25}{r['hit@1']:>8}{r['recall@5']:>8}"
              f"{r['recall@10']:>8}{r['mrr@10']:>8}{r['ms_per_query']:>9}")

    # Show which one won
    if results:
        best_hit = max(results, key=lambda r: r["hit@1"])
        best_mrr = max(results, key=lambda r: r["mrr@10"])
        print(f"\nBest Hit@1: {best_hit['name']} ({best_hit['hit@1']})")
        print(f"Best MRR@10: {best_mrr['name']} ({best_mrr['mrr@10']})")


if __name__ == "__main__":
    main()
