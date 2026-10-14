#!/usr/bin/env python3
"""Download the optional Qwen3 GGUF quality-tier embedding model into ``models/gguf/``.

Idempotent: skips if the target file already exists. Uses a HuggingFace mirror
by default because direct huggingface.co is often unreachable from CN networks.

    python scripts/fetch_model.py
    python scripts/fetch_model.py --file Qwen3-Embedding-0.6B-Q8_0.gguf \
        --repo Qwen/Qwen3-Embedding-0.6B-GGUF
"""
from __future__ import annotations

import argparse
import os
import shutil
import sys
from pathlib import Path

DEFAULT_REPO = "mradermacher/Qwen3-Embedding-0.6B-GGUF"
DEFAULT_FILE = "Qwen3-Embedding-0.6B.Q4_K_M.gguf"
DEFAULT_ENDPOINT = "https://hf-mirror.com"


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n", 1)[0])
    ap.add_argument("--repo", default=DEFAULT_REPO)
    ap.add_argument("--file", default=DEFAULT_FILE)
    ap.add_argument("--out", default=str(Path("models") / "gguf"))
    ap.add_argument("--endpoint", default=DEFAULT_ENDPOINT,
                    help="HF endpoint mirror (default hf-mirror.com); '' = official site")
    ap.add_argument("--force", action="store_true", help="re-download even if present")
    args = ap.parse_args()

    if args.endpoint:
        os.environ.setdefault("HF_ENDPOINT", args.endpoint)
    out_dir = Path(args.out)
    out_dir.mkdir(parents=True, exist_ok=True)
    dst = out_dir / Path(args.file).name

    if dst.exists() and dst.stat().st_size > 0 and not args.force:
        print(f"already present: {dst} ({dst.stat().st_size / 1e6:.0f} MB)")
        return 0

    try:
        from huggingface_hub import hf_hub_download
    except ImportError:
        print("需要 huggingface_hub（随 sentence-transformers/主依赖附带）："
              "pip install huggingface_hub", file=sys.stderr)
        return 2

    print(f"downloading {args.repo}/{args.file} via {args.endpoint or 'huggingface.co'} ...")
    try:
        cached = hf_hub_download(repo_id=args.repo, filename=args.file)
    except Exception as exc:  # noqa: BLE001
        print(f"下载失败: {exc}\n"
              "  可换镜像: --endpoint https://hf-mirror.com\n"
              "  或手动下载 .gguf 放到 " + str(dst) + " 后重试。", file=sys.stderr)
        return 1
    shutil.copy(cached, dst)
    print(f"saved {dst} ({dst.stat().st_size / 1e6:.0f} MB)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
