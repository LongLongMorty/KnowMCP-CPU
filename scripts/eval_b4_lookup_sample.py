#!/usr/bin/env python3
"""B.4: manual lookup_facts sample on 10 pilot questions (prints raw results)."""

import json
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from knowmcp.config import Settings
from knowmcp.embeddings import build_embedding_provider
from knowmcp.indexing import IndexPipeline, IndexState
from knowmcp.services import FactsService
from knowmcp.vectorstore import SqliteVectorStore

DS = ROOT / "data/multimodal_table_recognition"
SAMPLE_IDS = [26, 27, 28, 33, 39, 43, 45, 63, 34, 67]


def main():
    sys.stdout.reconfigure(encoding="utf-8")
    pilot = {q["id"]: q for q in map(json.loads, (DS / "answers.pilot.jsonl").open(encoding="utf-8"))}
    cases = [pilot[i] for i in SAMPLE_IDS]
    settings = Settings()
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
        tmp = Path(tmp)
        store = SqliteVectorStore(tmp / "vectors.db")
        pipeline = IndexPipeline(settings, build_embedding_provider(settings.embedding),
                                 store, IndexState(tmp / "manifest.db"))
        for name in dict.fromkeys(q["file"] for q in cases):
            pipeline.index_path("pilot", DS / "files" / name)
        pipeline.close()
        facts = FactsService(store)

        for q in cases:
            ev = q["evidence"]
            parts = [p for seg in str(ev["row"]).split("/") for p in seg.split("=") if p.strip()]
            row = parts[0]
            col = str(ev.get("col") or (parts[1] if len(parts) > 1 else ""))
            hits = facts.lookup("pilot", row=row, col=col, limit=5)
            gold = q["answer"].get("value")
            print(f"\nQ{q['id']:03d} {q['file']} p.{ev.get('page')} row={ev['row']!r} col={ev.get('col')!r}")
            print(f"  query: row={row!r} col={col!r}  gold={gold!r}  hits={len(hits)}")
            for h in hits[:3]:
                c = h["citation"]
                print(f"    {Path(c['source_path']).name} p.{c.get('page')} "
                      f"{c.get('row_label')!r} | {c.get('col_label')!r} = {h.get('value')!r}")


if __name__ == "__main__":
    main()
