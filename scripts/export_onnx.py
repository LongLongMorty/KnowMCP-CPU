"""Export a BERT-style sentence-transformers model (default bge-small-zh-v1.5) to
ONNX for the torch-free ``onnx`` embedding provider, and check equivalence.

Needs the torch stack once, on the build machine (``pip install -e ".[bge,dev]"``):

    python scripts/export_onnx.py                       # fp32 + int8, 500 sample chunks
    python scripts/export_onnx.py --samples 200 --no-int8

Writes ``models/onnx/<model>/``: model.onnx, model.int8.onnx, tokenizer.json and
knowmcp_onnx.json (pooling / lower-casing / max length), then reports:

- token ids: ``tokenizers`` (what the provider uses) vs the HF tokenizer;
- cosine of ONNX vs sentence-transformers vectors over real indexed chunks
  (sampled from data/vectors.db) plus eval queries (with the query prompt);
- cosine of ONNX vs the vectors already stored in data/vectors.db.
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import sqlite3
import sys
import time
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from knowmcp.text import normalize  # noqa: E402

QUERY_PROMPT = "为这个句子生成表示以用于检索相关文章："


def sample_chunks(db: Path, limit: int) -> list[tuple[str, np.ndarray]]:
    if not db.exists():
        return []
    con = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
    rows = con.execute(
        "SELECT text, dense FROM chunks ORDER BY substr(id, 1, 8) LIMIT ?", (limit,)
    ).fetchall()
    con.close()
    return [(text, np.frombuffer(dense, dtype=np.float32)) for text, dense in rows]


def load_queries(limit: int) -> list[str]:
    path = ROOT / "scripts" / "eval_queries_408.json"
    if not path.exists():
        return []
    return [item["query"] for item in json.loads(path.read_text(encoding="utf-8"))][:limit]


def export(model, out: Path, opset: int) -> Path:
    import torch

    class _Encoder(torch.nn.Module):
        # Keyword call: BertModel.forward's positional order changed in
        # transformers 5, so tracing it positionally breaks.
        def __init__(self, inner):
            super().__init__()
            self.inner = inner

        def forward(self, input_ids, attention_mask, token_type_ids):
            return self.inner(input_ids=input_ids, attention_mask=attention_mask,
                              token_type_ids=token_type_ids).last_hidden_state

    bert = _Encoder(model[0].auto_model).eval()
    sample = model.tokenizer(["示例 text"], return_tensors="pt")
    names = ["input_ids", "attention_mask", "token_type_ids"]
    axes = {name: {0: "batch", 1: "seq"} for name in names}
    axes["last_hidden_state"] = {0: "batch", 1: "seq"}
    path = out / "model.onnx"
    with torch.no_grad():
        torch.onnx.export(
            bert,
            (sample["input_ids"], sample["attention_mask"], sample["token_type_ids"]),
            str(path),
            input_names=names,
            output_names=["last_hidden_state"],
            dynamic_axes=axes,
            opset_version=opset,
            dynamo=False,
        )
    return path


def ort_embed(session, tokenizer, texts, lower: bool, max_len: int, batch: int = 32):
    tokenizer.enable_truncation(max_len)
    tokenizer.enable_padding()
    out = []
    for start in range(0, len(texts), batch):
        part = [t.lower() if lower else t for t in texts[start : start + batch]]
        enc = tokenizer.encode_batch(part)
        feed = {
            "input_ids": np.array([e.ids for e in enc], dtype=np.int64),
            "attention_mask": np.array([e.attention_mask for e in enc], dtype=np.int64),
            "token_type_ids": np.array([e.type_ids for e in enc], dtype=np.int64),
        }
        hidden = session.run(["last_hidden_state"], feed)[0]
        cls = hidden[:, 0]
        out.append(cls / np.linalg.norm(cls, axis=1, keepdims=True))
    return np.concatenate(out)


def cos_stats(a: np.ndarray, b: np.ndarray) -> dict:
    cos = np.sum(a * b, axis=1) / (np.linalg.norm(a, axis=1) * np.linalg.norm(b, axis=1))
    return {"n": int(len(cos)), "mean": float(cos.mean()), "min": float(cos.min())}


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--model", default="BAAI/bge-small-zh-v1.5")
    ap.add_argument("--out", default=None, help="default: models/onnx/<model basename>")
    ap.add_argument("--db", default=str(ROOT / "data" / "vectors.db"))
    ap.add_argument("--samples", type=int, default=500)
    ap.add_argument("--queries", type=int, default=132)
    ap.add_argument("--opset", type=int, default=17)
    ap.add_argument("--no-int8", action="store_true")
    ap.add_argument("--report", default=None, help="write the equivalence report as JSON")
    args = ap.parse_args()

    os.environ.setdefault("HF_HUB_OFFLINE", "1")
    import onnxruntime as ort
    from sentence_transformers import SentenceTransformer
    from tokenizers import Tokenizer

    out = Path(args.out or ROOT / "models" / "onnx" / args.model.split("/")[-1])
    out.mkdir(parents=True, exist_ok=True)
    model = SentenceTransformer(args.model, device="cpu", local_files_only=True)
    pool = model[1]
    pooling = getattr(pool, "pooling_mode", None)  # sentence-transformers >= 6
    if pooling is None:
        pooling = pool.get_pooling_mode_str()
    if pooling != "cls" or len(model) != 3:
        raise SystemExit(f"only CLS pooling + Normalize models are supported (got {pooling})")
    lower = bool(getattr(model[0], "do_lower_case", False))
    max_len = int(model.max_seq_length)

    t0 = time.perf_counter()
    fp32 = export(model, out, args.opset)
    model.tokenizer.backend_tokenizer.save(str(out / "tokenizer.json"))
    meta = {"model_name": args.model, "pooling": "cls", "normalize": True,
            "do_lower_case": lower, "max_seq_length": max_len,
            "dimension": model.get_embedding_dimension()}
    (out / "knowmcp_onnx.json").write_text(json.dumps(meta, indent=2), encoding="utf-8")
    files = {"model.onnx": fp32}
    if not args.no_int8:
        from onnxruntime.quantization import QuantType, quantize_dynamic

        int8 = out / "model.int8.onnx"
        quantize_dynamic(str(fp32), str(int8), weight_type=QuantType.QInt8)
        files["model.int8.onnx"] = int8
    print(f"exported in {time.perf_counter() - t0:.1f}s -> {out}")
    for name, path in files.items():
        print(f"  {name}: {path.stat().st_size / 2**20:.1f} MB")
    readme = Path(model.tokenizer.name_or_path) / "README.md"
    if readme.is_file():
        shutil.copy(readme, out / "MODEL_README.md")

    chunks = sample_chunks(Path(args.db), args.samples)
    docs = [normalize(text) for text, _ in chunks]
    queries = [QUERY_PROMPT + normalize(q) for q in load_queries(args.queries)]
    texts = docs + queries
    if not texts:
        raise SystemExit("no sample texts (data/vectors.db and eval queries missing)")

    tok = Tokenizer.from_file(str(out / "tokenizer.json"))
    tok.enable_truncation(max_len)
    hf = model.tokenizer([t.lower() if lower else t for t in texts], truncation=True,
                         max_length=max_len)["input_ids"]
    fast = [e.ids for e in tok.encode_batch([t.lower() if lower else t for t in texts])]
    same_ids = sum(a == b for a, b in zip(hf, fast, strict=True))

    st = model.encode(texts, batch_size=32, normalize_embeddings=True, convert_to_numpy=True)
    report = {"model": args.model, "texts": len(texts), "docs": len(docs),
              "queries": len(queries), "token_ids_equal": f"{same_ids}/{len(texts)}"}
    stored = np.stack([vec for _, vec in chunks]) if chunks else None
    if stored is not None:
        report["st_vs_stored"] = cos_stats(st[: len(docs)], stored)
    for name, path in files.items():
        session = ort.InferenceSession(str(path), providers=["CPUExecutionProvider"])
        vecs = ort_embed(session, tok, texts, lower, max_len)
        entry = {"onnx_vs_st": cos_stats(vecs, st)}
        if stored is not None:
            entry["onnx_vs_stored"] = cos_stats(vecs[: len(docs)], stored)
        report[name] = entry
    print(json.dumps(report, indent=2, ensure_ascii=False))
    if args.report:
        Path(args.report).write_text(json.dumps(report, indent=2, ensure_ascii=False),
                                     encoding="utf-8")


if __name__ == "__main__":
    main()
