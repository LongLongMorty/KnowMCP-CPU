#!/usr/bin/env python3
"""Index the bundled ``sample/`` corpus so a fresh install has data to search.

Idempotent: unchanged files are skipped by the incremental indexer, so running
it again is cheap.

    python scripts/seed_demo.py                 # -> collection "demo"
    python scripts/seed_demo.py --collection kb --path my_docs --force
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n", 1)[0])
    ap.add_argument("--collection", default="demo")
    ap.add_argument("--path", default="sample")
    ap.add_argument("--force", action="store_true")
    args = ap.parse_args()

    root = Path(args.path)
    if not root.is_dir():
        print(f"no sample dir '{root}', skip seeding")
        return 0

    from knowmcp.app import get_app

    app = get_app()
    stats = app.sync.index_and_register(args.collection, root, force=args.force)
    print(
        f"seeded '{args.collection}' from {root}: "
        f"{stats.files_indexed} indexed / {stats.files_skipped} skipped / "
        f"{stats.chunks_written} chunks ({stats.elapsed_seconds}s)"
    )
    for err in stats.errors:
        print("  !", err, file=sys.stderr)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
