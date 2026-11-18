"""Verify Stage A on an existing private benchmark index; never re-embed."""
from __future__ import annotations

import argparse
import json
import time
from collections import Counter
from pathlib import Path

from bench_corpus import first_rank, metrics

from knowmcp.app import App
from knowmcp.config import Settings
from knowmcp.models import SearchResult


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out-dir", required=True)
    parser.add_argument("--queries", required=True)
    args = parser.parse_args()
    out = Path(args.out_dir).resolve()
    snapshot = json.loads((out / "settings.json").read_text(encoding="utf-8"))
    snapshot["store"]["path"] = ""
    settings = Settings(_env_file=None, data_dir=out / "index",
                        **{k: v for k, v in snapshot.items() if k in {
                            "embedding", "indexing", "ocr", "store", "retrieval", "rerank"}})
    settings.embedding.preload = False
    settings.sync.enabled = False
    settings.watch.enabled = False
    cases = json.loads(Path(args.queries).read_text(encoding="utf-8"))
    if isinstance(cases, dict):
        cases = cases["queries"]
    app = App(settings)
    try:
        started = time.perf_counter()
        refresh = app.pipeline.refresh_reports("lenovo")
        refresh["elapsed_ms"] = (time.perf_counter() - started) * 1000
        reports = app.reports.list_reports("lenovo")["reports"]
        ids = {Path(r["source_path"]).name: r["report_id"] for r in reports}
        scopes = [app.reports.resolve("lenovo", c["query"]) for c in cases]
        actions = Counter(s["action"] for s in scopes)
        wrong_auto = [c["id"] for c, s in zip(cases, scopes, strict=True)
                      if s["action"] == "search" and s["report_ids"] != [ids[c["file"]]]]
        app.embedding.embed_query("warmup")
        per_query = []
        latencies = []
        for _ in range(3):
            times = []
            for case in cases:
                start = time.perf_counter()
                response = app.reports.search("lenovo", case["query"],
                                               report_ids=[ids[case["file"]]], limit=10)
                times.append((time.perf_counter() - start) * 1000)
                if not latencies:
                    results = [SearchResult.model_validate(r) for r in response["results"]]
                    per_query.append({"id": case["id"], "action": response["scope"]["action"],
                                      "evidence_rank": first_rank(results, case, True),
                                      "file": case["file"]})
            latencies.append({"mean_ms": sum(times) / len(times), "all_ms": times})
        report = {"refresh": refresh, "catalog": reports, "automatic_actions": dict(actions),
                  "automatic_wrong_source_ids": wrong_auto,
                  "manual_evidence_metrics": metrics([r["evidence_rank"] for r in per_query]),
                  "manual_latency": latencies, "per_query": per_query,
                  "note": "Manual IDs use the gold source; automatic actions are scope decisions, not retrieval accuracy."}
        (out / "report-scope_report.json").write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
        print(json.dumps({k: v for k, v in report.items() if k not in {"catalog", "per_query", "manual_latency"}}, ensure_ascii=True))
    finally:
        app.close()


if __name__ == "__main__":
    main()
