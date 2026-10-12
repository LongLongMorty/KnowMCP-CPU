#!/usr/bin/env python3
"""Compare embedding models (dense, CPU) on this machine's corpus.

Usage:
    python scripts/bench_embedding.py --out report.json \
        BAAI/bge-m3 microsoft/harrier-oss-v1-0.6b

Builds a corpus from data/corpus/** using the project parsers, runs a small
labeled query set, and reports: dim, load time, docs/sec, ms/query,
Precision@1 and MRR@10, plus RSS after load.
"""
from __future__ import annotations

import argparse
import gc
import glob
import json
import os
import time
from pathlib import Path

import numpy as np

QUERIES: list[tuple[str, list[str]]] = [
    ("怎么保证消息重复消费时的幂等写", ["幂等"]),
    ("消息队列消息积压了怎么办", ["积压"]),
    ("RocketMQ 和 Kafka 怎么选", ["RocketMQ", "Kafka"]),
    ("美团AI全栈工程师在哪个城市", ["工作地点", "望京"]),
    ("快手全栈实习生的地点", ["工作地点", "北京"]),
    ("Whispp 面向什么人群、市场如何", ["Whispp"]),
    ("沙哑声音能不能恢复", ["沙哑", "声音"]),
    ("声带振动相关的分析", ["声带"]),
    ("种猪遗传评估的准确性", ["遗传评估"]),
    ("草鱼 2024 年产量", ["草鱼"]),
    ("淡水鱼基因组育种进展", ["基因组"]),
    ("中国养猪的联合育种", ["联合育种", "育种"]),
]


def build_corpus(max_docs: int, per_file: int = 25, ocr: bool = True) -> list[str]:
    from knowmcp.chunking.splitter import ChunkSplitter
    from knowmcp.config import OcrSettings
    from knowmcp.ocr import build_ocr
    from knowmcp.parsers.document import DocumentParser

    engine = build_ocr(OcrSettings(enabled=ocr))
    parser = DocumentParser(ocr=engine)
    ctx = "ocr=on" if engine is not None else "ocr=off"
    print(f"parser: {ctx}", flush=True)
    splitter = ChunkSplitter(chunk_size=300, chunk_overlap=0)
    docs: list[str] = []
    files = sorted(glob.glob("data/corpus/**/*", recursive=True))
    for path in files:
        if not os.path.isfile(path):
            continue
        try:
            blocks = parser.parse(Path(path))
        except Exception:  # noqa: BLE001
            continue
        taken = 0
        for chunk in splitter.split(blocks):
            text = chunk.text.strip()
            if len(text) >= 40:
                docs.append(text)
                taken += 1
                if taken >= per_file:
                    break
        if len(docs) >= max_docs:
            break
    return docs[:max_docs]


def rss_mb() -> float:
    try:
        import psutil

        return psutil.Process().memory_info().rss / 1024 / 1024
    except Exception:  # noqa: BLE001
        return -1.0


def evaluate(model_name: str, docs: list[str]) -> dict:
    from sentence_transformers import SentenceTransformer

    t0 = time.perf_counter()
    model = SentenceTransformer(model_name, device="cpu", local_files_only=True)
    load_s = time.perf_counter() - t0
    try:
        dim = model.get_embedding_dimension()
    except AttributeError:  # older sentence-transformers
        dim = model.get_sentence_embedding_dimension()

    t0 = time.perf_counter()
    doc_vecs = model.encode(docs, batch_size=16, normalize_embeddings=True,
                            show_progress_bar=False)
    corpus_s = time.perf_counter() - t0

    # Instruction-tuned models need their query prompt (same rule as the server).
    from knowmcp.embeddings.bge import resolve_query_prompt_name

    prompt_name = resolve_query_prompt_name(getattr(model, "prompts", None))
    prompt = model.prompts[prompt_name] if prompt_name else None

    t0 = time.perf_counter()
    q_vecs = model.encode([q for q, _ in QUERIES], batch_size=8, prompt=prompt,
                          normalize_embeddings=True, show_progress_bar=False)
    query_s = time.perf_counter() - t0

    doc_vecs = np.asarray(doc_vecs, dtype="float32")
    q_vecs = np.asarray(q_vecs, dtype="float32")
    sims = q_vecs @ doc_vecs.T  # (Q, D)

    hits1 = 0
    rr = 0.0
    per_query = []
    for i, (query, keywords) in enumerate(QUERIES):
        order = np.argsort(-sims[i])
        rank = None
        for pos, idx in enumerate(order[:10], start=1):
            if any(kw in docs[idx] for kw in keywords):
                rank = pos
                break
        if rank == 1:
            hits1 += 1
        if rank:
            rr += 1.0 / rank
        per_query.append({
            "query": query,
            "rank": rank,
            "top1": docs[order[0]][:60],
            "top1_score": float(sims[i][order[0]]),
        })

    n = len(QUERIES)
    return {
        "model": model_name,
        "query_prompt": prompt_name,
        "dim": int(dim),
        "load_s": round(load_s, 2),
        "corpus_docs": len(docs),
        "corpus_s": round(corpus_s, 2),
        "docs_per_s": round(len(docs) / corpus_s, 1) if corpus_s else None,
        "ms_per_query": round(query_s / n * 1000, 1),
        "precision_at_1": round(hits1 / n, 3),
        "mrr_at_10": round(rr / n, 3),
        "rss_mb": round(rss_mb(), 0),
        "per_query": per_query,
    }


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("models", nargs="+")
    ap.add_argument("--max-docs", type=int, default=200)
    ap.add_argument("--no-ocr", action="store_true", help="disable OCR when parsing corpus")
    ap.add_argument("--out", default="bench_report.json")
    args = ap.parse_args()

    docs = build_corpus(args.max_docs, ocr=not args.no_ocr)
    print(f"corpus: {len(docs)} docs", flush=True)

    results = []
    for name in args.models:
        print(f"=== {name} ===", flush=True)
        try:
            res = evaluate(name, docs)
            print(json.dumps({k: v for k, v in res.items() if k != "per_query"},
                             ensure_ascii=False), flush=True)
            results.append(res)
        except Exception as exc:  # noqa: BLE001
            print(f"FAILED {name}: {exc}", flush=True)
            results.append({"model": name, "error": str(exc)})
        gc.collect()

    Path(args.out).write_text(
        json.dumps(results, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    print("written", args.out, flush=True)


if __name__ == "__main__":
    main()
