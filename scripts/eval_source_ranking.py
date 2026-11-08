#!/usr/bin/env python3
"""Evaluate labeled retrieval evidence on a private SQLite snapshot."""
from __future__ import annotations

import argparse
import hashlib
import json
import sqlite3
import time
import unicodedata
from difflib import SequenceMatcher
from pathlib import Path


def _normalize(text: str) -> str:
    return "".join(unicodedata.normalize("NFKC", text).casefold().split())


def judge_evidence(results: list[dict], requirements: list[list[dict]]) -> str:
    """A requirement is satisfied by any alternative; all requirements are needed."""
    if not requirements:
        return "unjudged"
    satisfied = 0
    for alternatives in requirements:
        found = any(
            _normalize(alt["source"]) in _normalize(row["relative_path"])
            and _normalize(alt["text"]) in _normalize(row["text"])
            for alt in alternatives for row in results
        )
        satisfied += int(found)
    return "direct" if satisfied == len(requirements) else "partial" if satisfied else "none"


def candidate_duplicate_pairs(results: list[dict]) -> list[tuple[int, int]]:
    """Flag similar results for human review, not a claim of semantic equality."""
    pairs = []
    for i, left in enumerate(results):
        a = _normalize(left["text"])
        if len(a) < 100:
            continue
        for j in range(i + 1, len(results)):
            right = results[j]
            b = _normalize(right["text"])
            if (left["collection"] == right["collection"] and len(b) >= 100
                    and SequenceMatcher(None, a, b, autojunk=False).ratio() >= 0.85):
                pairs.append((i + 1, j + 1))
    return pairs


def validate_cases(cases: list[dict]) -> None:
    ids: set[str] = set()
    groups: dict[str, str] = {}
    for case in cases:
        if not all(case.get(key) for key in ("id", "group", "split", "query")):
            raise ValueError("case is missing required fields")
        if case["id"] in ids or case["split"] not in {"dev", "holdout", "observe"}:
            raise ValueError("duplicate id or invalid split")
        ids.add(case["id"])
        previous = groups.setdefault(case["group"], case["split"])
        if previous != case["split"]:
            raise ValueError("fact group crosses splits")
        requirements = case.get("requirements", [])
        if case["split"] != "observe" and not requirements:
            raise ValueError("scored case requires evidence")
        if case["split"] == "observe" and requirements:
            raise ValueError("observation case cannot be scored")
        for alternatives in requirements:
            if not alternatives or any(not alt.get("source") or not alt.get("text") for alt in alternatives):
                raise ValueError("empty evidence alternative")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--queries", required=True, type=Path)
    parser.add_argument("--snapshot", required=True, type=Path)
    parser.add_argument("--work", required=True, type=Path, help="new disposable SQLite working copy")
    parser.add_argument("--out", required=True, type=Path)
    parser.add_argument("--collection", required=True)
    parser.add_argument("--limit", type=int, default=5)
    parser.add_argument("--rounds", type=int, default=1)
    parser.add_argument("--verify-live", action="store_true")
    parser.add_argument("--near-dedup", action="store_true", help="enable candidate near deduplication")
    args = parser.parse_args()
    if args.limit != 5 or args.rounds < 1:
        parser.error("limit must be 5 and rounds must be positive")
    cases = json.loads(args.queries.read_text(encoding="utf-8"))
    validate_cases(cases)
    if args.work.exists() or args.out.exists():
        raise FileExistsError("refusing to overwrite work database or output")
    args.work.parent.mkdir(parents=True, exist_ok=True)
    snapshot_hash = hashlib.file_digest(args.snapshot.open("rb"), "sha256").hexdigest()
    source = sqlite3.connect(args.snapshot.resolve().as_uri() + "?mode=ro", uri=True)
    copy = sqlite3.connect(args.work)
    source.backup(copy)
    if copy.execute("PRAGMA quick_check").fetchone()[0] != "ok":
        raise RuntimeError("working copy failed quick_check")
    copy.close()
    source.close()

    from knowmcp.config import Settings
    from knowmcp.embeddings import build_embedding_provider
    from knowmcp.hardware import resolve_resources
    from knowmcp.rerank import NoopReranker, build_reranker
    from knowmcp.services import RetrievalService
    from knowmcp.vectorstore import SqliteVectorStore

    settings = Settings()
    resolve_resources(settings)
    settings.embedding.disk_cache = False
    store = SqliteVectorStore(args.work, keyword_search=settings.store.keyword_search,
                              rrf_k=settings.store.rrf_k)
    embedding = build_embedding_provider(settings.embedding)
    reranker = build_reranker(settings.rerank)
    retrieval = RetrievalService(
        embedding, store, reranker=reranker,
        candidate_multiplier=1 if isinstance(reranker, NoopReranker) else settings.rerank.candidate_multiplier,
        min_score=settings.retrieval.min_score, max_per_source=settings.retrieval.max_per_source,
        max_limit=settings.retrieval.max_limit, max_response_chars=settings.retrieval.max_response_chars,
        near_dedup=args.near_dedup,
    )
    embedding.embed_query("warmup")
    if args.verify_live:
        import httpx

        with httpx.Client(base_url="http://127.0.0.1:8001", timeout=30, trust_env=False) as client:
            for case in cases[:3]:
                local = retrieval.search(args.collection, case["query"], limit=args.limit)
                response = client.get("/api/search", params={"collection": args.collection,
                                      "q": case["query"], "limit": args.limit})
                response.raise_for_status()
                live_ids = [row["id"] for row in response.json()["results"]]
                if [row.id for row in local] != live_ids:
                    raise RuntimeError(f"snapshot/live mismatch for {case['id']}")
        print("snapshot/live: first 3 queries match")
    records = []
    for round_number in range(args.rounds):
        for case in cases:
            start = time.perf_counter()
            results = retrieval.search(args.collection, case["query"], limit=args.limit)
            elapsed = (time.perf_counter() - start) * 1000
            rows = [row.model_dump(mode="json") for row in results]
            req = case.get("requirements", [])
            records.append({"id": case["id"], "split": case["split"], "round": round_number + 1,
                            "top1": judge_evidence(rows[:1], req), "top5": judge_evidence(rows, req),
                            "similarity_flags": candidate_duplicate_pairs(rows),
                            "elapsed_ms": round(elapsed, 3), "results": rows})
    report = {"snapshot_sha256": snapshot_hash,
              "queries_sha256": hashlib.file_digest(args.queries.open("rb"), "sha256").hexdigest(),
              "model": settings.embedding.model_name, "keyword": settings.store.keyword_search,
              "rerank": settings.rerank.provider, "candidate_multiplier": settings.rerank.candidate_multiplier,
              "limit": args.limit, "rounds": args.rounds, "near_dedup": args.near_dedup, "records": records}
    with args.out.open("x", encoding="utf-8") as handle:
        json.dump(report, handle, ensure_ascii=False, indent=2)
    print("queries", len(cases), "rounds", args.rounds, "records", len(records))
    for split in ("dev", "holdout", "observe"):
        rows = [r for r in records if r["split"] == split and r["round"] == 1]
        print(split, "count", len(rows), "top1_direct", sum(r["top1"] == "direct" for r in rows),
              "top5_direct", sum(r["top5"] == "direct" for r in rows))
    store.close()
    close = getattr(embedding, "close", None)
    if close:
        close()
    if hashlib.file_digest(args.snapshot.open("rb"), "sha256").hexdigest() != snapshot_hash:
        raise RuntimeError("snapshot changed")


if __name__ == "__main__":
    main()
