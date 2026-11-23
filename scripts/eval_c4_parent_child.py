#!/usr/bin/env python3
"""C.4 eval: parent-child chunking, same metrics on old and new code.

Run once per code version; KNOWMCP_SRC points at the src/ to test (default:
this checkout). Data always comes from this checkout. Writes per-question
results to --out (JSON) so two runs can be diffed.

Metrics (pilot native_pdf, 50 questions):
- chunks / embed_store seconds
- Hit@1, Hit@5 (file), page match (top-1)
- row-in-top5: every part of evidence.row ("单项计提/期末" -> both parts),
  label-normalized (NFKC, no whitespace), appears in one top-5 chunk
- context completeness: same row test on the context returned for the top-1
  chunk, by read_context(1,1) and, when available, read_context_by_parent
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
import tempfile
import unicodedata
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, os.environ.get("KNOWMCP_SRC", str(ROOT / "src")))

from knowmcp.config import Settings  # noqa: E402
from knowmcp.embeddings import build_embedding_provider  # noqa: E402
from knowmcp.indexing import IndexPipeline, IndexState  # noqa: E402
from knowmcp.rerank import build_reranker  # noqa: E402
from knowmcp.services import RetrievalService  # noqa: E402
from knowmcp.vectorstore import SearchMode, SqliteVectorStore  # noqa: E402

DS = ROOT / "data/multimodal_table_recognition"


def norm(text: str) -> str:
    return "".join(unicodedata.normalize("NFKC", text).split())


def row_parts(row: str) -> list[str]:
    # "国别=美国" -> value side only; "单项计提/期末" -> both parts
    parts = [p.split("=")[-1] for p in re.split(r"[/／]", row)]
    return [norm(p) for p in parts if norm(p)]


def has_row(text: str, parts: list[str]) -> bool:
    t = norm(text)
    return all(p in t for p in parts)


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", required=True)
    args = ap.parse_args()
    sys.stdout.reconfigure(encoding="utf-8")
    pilot = [json.loads(x) for x in (DS / "answers.pilot.jsonl").open(encoding="utf-8")]
    cases = [q for q in pilot if q["source_type"] == "native_pdf"]
    settings = Settings()
    tmp = Path(tempfile.mkdtemp())
    store = SqliteVectorStore(tmp / "vectors.db")
    state = IndexState(tmp / "manifest.db")
    embedding = build_embedding_provider(settings.embedding)
    embedding.embed_query("warm up")  # model load not counted in embed_store
    pipeline = IndexPipeline(settings, embedding, store, state)
    chunks = 0
    embed_s = 0.0
    for pdf in dict.fromkeys(DS / "files" / q["file"] for q in cases):
        stats = pipeline.index_path("pilot", pdf)
        chunks += stats.chunks_written
        embed_s += stats.phase_seconds.get("embed_store", 0.0)
    pipeline.close()
    kinds = dict(store._conn.execute(
        "SELECT json_extract(metadata,'$.kind'), COUNT(*) FROM chunks GROUP BY 1").fetchall())
    retrieval = RetrievalService(
        embedding, store, reranker=build_reranker(settings.rerank),
        candidate_multiplier=settings.rerank.candidate_multiplier)
    has_parent = hasattr(retrieval, "read_context_by_parent")
    per_q = []
    for case in cases:
        ev = case.get("evidence") or {}
        res = retrieval.search("pilot", case["question"], limit=5, mode=SearchMode.HYBRID)
        rank = next((i for i, r in enumerate(res, 1) if case["file"] in r.relative_path), None)
        rec = {"id": case["id"], "type": case["question_type"], "rank": rank,
               "page_ok": bool(res) and ev.get("page") is not None
               and res[0].metadata.get("page") == ev["page"]}
        parts = row_parts(str(ev["row"])) if ev.get("row") else None
        if parts and res:
            rec["row_top5"] = any(has_row(r.text, parts) for r in res)
            fixed = retrieval.read_context("pilot", res[0].id, before=1, after=1, max_chars=6000)
            rec["row_fixed"] = has_row(" ".join(r["text"] for r in fixed["results"]), parts)
            rec["fixed_chars"] = sum(len(r["text"]) for r in fixed["results"])
            if has_parent:
                par = retrieval.read_context_by_parent("pilot", res[0].id, max_chars=6000)
                rec["row_parent"] = has_row(" ".join(r["text"] for r in par["results"]), parts)
                rec["parent_chars"] = sum(len(r["text"]) for r in par["results"])
        per_q.append(rec)
    store.close()
    state.close()
    n = len(per_q)
    rowq = [r for r in per_q if "row_top5" in r]
    summary = {
        "chunks": chunks, "kinds": kinds, "embed_store_s": round(embed_s, 2),
        "hit1": sum(r["rank"] == 1 for r in per_q), "hit5": sum(r["rank"] is not None for r in per_q),
        "page_ok": sum(r["page_ok"] for r in per_q), "n": n, "row_n": len(rowq),
        "row_top5": sum(r["row_top5"] for r in rowq),
        "row_fixed": sum(r["row_fixed"] for r in rowq),
        "fixed_chars_avg": round(sum(r["fixed_chars"] for r in rowq) / max(len(rowq), 1)),
    }
    if has_parent:
        summary["row_parent"] = sum(r["row_parent"] for r in rowq)
        summary["parent_chars_avg"] = round(sum(r["parent_chars"] for r in rowq) / max(len(rowq), 1))
    Path(args.out).write_text(json.dumps({"summary": summary, "per_q": per_q},
                                         ensure_ascii=False, indent=1), encoding="utf-8")
    print(json.dumps(summary, ensure_ascii=False))


if __name__ == "__main__":
    main()
