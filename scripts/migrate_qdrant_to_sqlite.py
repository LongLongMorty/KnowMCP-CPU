"""Copy an embedded Qdrant store (QDRANT__PATH) into the SQLite store.

Vectors are copied as-is, so nothing is re-embedded and the manifest stays
valid. The Qdrant directory is only read, never modified. Stop the server
first: embedded Qdrant allows one process at a time.

    python scripts/migrate_qdrant_to_sqlite.py [--qdrant qdrant_data] [--sqlite data/vectors.db]
"""

from __future__ import annotations

import argparse
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from knowmcp.config import Settings  # noqa: E402
from knowmcp.embeddings.base import SparseVector  # noqa: E402
from knowmcp.models import Chunk, ContentType  # noqa: E402
from knowmcp.vectorstore import SqliteVectorStore  # noqa: E402
from knowmcp.vectorstore.qdrant_store import DENSE_VECTOR_NAME, SPARSE_VECTOR_NAME  # noqa: E402


def main() -> int:
    settings = Settings()
    ap = argparse.ArgumentParser()
    ap.add_argument("--qdrant", default=settings.qdrant.path or "qdrant_data")
    ap.add_argument("--sqlite", default=settings.vector_db_path)
    ap.add_argument("--batch", type=int, default=256)
    args = ap.parse_args()

    from qdrant_client import QdrantClient

    if not Path(args.qdrant).exists():
        print(f"Qdrant directory not found: {args.qdrant}")
        return 1
    source = QdrantClient(path=args.qdrant)
    target = SqliteVectorStore(args.sqlite)
    failed = False
    try:
        for info in source.get_collections().collections:
            name = info.name
            config = source.get_collection(name).config.params
            dim = config.vectors[DENSE_VECTOR_NAME].size
            has_sparse = bool(config.sparse_vectors)
            target.ensure_collection(name, dense_dim=dim, sparse=has_sparse)
            started, copied, offset = time.perf_counter(), 0, None
            while True:
                points, offset = source.scroll(
                    name, limit=args.batch, offset=offset, with_payload=True, with_vectors=True
                )
                if not points:
                    break
                chunks, dense, sparse = [], [], []
                for point in points:
                    p = point.payload or {}
                    chunks.append(Chunk(
                        id=str(point.id), text=p.get("text", ""), collection=name,
                        source_path=p.get("source_path", ""), relative_path=p.get("relative_path", ""),
                        content_type=ContentType(p.get("content_type", ContentType.TEXT.value)),
                        chunk_index=int(p.get("chunk_index", 0)), file_hash=p.get("file_hash", ""),
                        metadata=p.get("metadata") or {},
                        modified_at=p.get("modified_at"), indexed_at=p.get("indexed_at"),
                    ))
                    vectors = point.vector or {}
                    dense.append(vectors[DENSE_VECTOR_NAME])
                    sv = vectors.get(SPARSE_VECTOR_NAME)
                    sparse.append(SparseVector(list(sv.indices), list(sv.values)) if sv else SparseVector([], []))
                target.upsert(chunks, dense, sparse if has_sparse else None)
                copied += len(points)
                if offset is None:
                    break
            expected = source.count(name, exact=True).count
            stored = target.count(name)
            status = "ok" if stored >= expected else "MISMATCH"
            failed |= status != "ok"
            print(f"{name}: copied {copied}, qdrant={expected}, sqlite={stored} "
                  f"({time.perf_counter() - started:.1f}s) {status}")
    finally:
        source.close()
        target.close()
    if not failed:
        print(f"Done. Set KNOWMCP_STORE__BACKEND=sqlite (default). {args.qdrant} was not modified.")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
