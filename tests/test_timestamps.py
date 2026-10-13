"""Search results carry modified_at / indexed_at so the agent can weigh freshness."""

from __future__ import annotations

import os
import sqlite3
import time
from datetime import datetime

import pytest

from knowmcp.app import App
from knowmcp.config import EmbeddingSettings, IndexingSettings, OcrSettings, Settings
from knowmcp.models import Chunk, ContentType, iso_time
from knowmcp.vectorstore import QdrantVectorStore, SearchMode, SqliteVectorStore

DIM = 8


@pytest.fixture
def app(tmp_path):
    instance = App(Settings(
        _env_file=None,
        data_dir=tmp_path / "data",
        embedding=EmbeddingSettings(provider="hashing", hash_dimension=64, cache_size=0),
        indexing=IndexingSettings(chunk_size=200, chunk_overlap=40, parse_in_subprocess=False),
        ocr=OcrSettings(enabled=False),
    ))
    yield instance
    instance.close()


def _parse(value: str) -> float:
    return datetime.fromisoformat(value).timestamp()


def _hit(app, collection, query):
    [hit] = app.retrieval.search(collection, query, limit=1, rerank=False)
    return hit


def test_iso_time_format():
    assert iso_time(None) is None
    value = iso_time(1_700_000_000.4)
    assert value is not None and "T" in value and value[-6] in "+-"  # has UTC offset
    assert _parse(value) == pytest.approx(1_700_000_000, abs=1)


def test_indexed_file_reports_its_mtime_and_index_time(app, tmp_path):
    doc = tmp_path / "kb" / "a.md"
    doc.parent.mkdir()
    doc.write_text("alpha knowledge text", encoding="utf-8")
    old = time.time() - 3 * 86400
    os.utime(doc, (old, old))
    before = time.time()
    app.pipeline.index_path("kb", doc.parent)
    hit = _hit(app, "kb", "alpha")
    assert _parse(hit.modified_at) == pytest.approx(old, abs=1)
    assert before - 1 <= _parse(hit.indexed_at) <= time.time() + 1
    assert "modified_at" in hit.model_dump(mode="json")

    newer = time.time() - 60
    doc.write_text("alpha knowledge text, revised", encoding="utf-8")
    os.utime(doc, (newer, newer))
    app.pipeline.index_path("kb", doc.parent)
    assert _parse(_hit(app, "kb", "alpha").modified_at) == pytest.approx(newer, abs=1)


def test_add_text_uses_add_time(app):
    before = time.time()
    app.pipeline.add_text("notes", "beta note content", source="note-1")
    hit = _hit(app, "notes", "beta")
    assert before - 1 <= _parse(hit.modified_at) <= time.time() + 1


def _old_schema_db(path):
    """A vectors.db as written before timestamp columns existed."""
    conn = sqlite3.connect(path)
    conn.executescript(
        f"""
        CREATE TABLE collections (name TEXT PRIMARY KEY, dim INTEGER NOT NULL,
            sparse INTEGER NOT NULL DEFAULT 0, created_at REAL NOT NULL);
        INSERT INTO collections VALUES ('c', {DIM}, 0, 0);
        CREATE TABLE chunks (
            rowid INTEGER PRIMARY KEY, id TEXT NOT NULL, collection TEXT NOT NULL,
            source_path TEXT NOT NULL, relative_path TEXT NOT NULL, content_type TEXT NOT NULL,
            chunk_index INTEGER NOT NULL, file_hash TEXT NOT NULL, text TEXT NOT NULL,
            metadata TEXT NOT NULL, dense BLOB NOT NULL, sparse TEXT, UNIQUE (collection, id));
        """
    )
    conn.commit()
    conn.close()


def test_old_database_is_upgraded_and_backfilled(app, tmp_path):
    path = tmp_path / "old.db"
    _old_schema_db(path)
    store = SqliteVectorStore(path)  # adds the columns
    chunk = Chunk(id="x", text="gamma", collection="c", source_path="/s/a.md", relative_path="a.md",
                  content_type=ContentType.MARKDOWN, chunk_index=0, file_hash="h")
    store.upsert([chunk], [[1.0] * DIM])  # modified_at None, like legacy rows
    [hit] = store.search("c", query_dense=[1.0] * DIM, query_sparse=None, limit=1, mode=SearchMode.DENSE)
    assert hit.modified_at is None
    assert store.fill_missing_times("c", {"/s/a.md": (1_700_000_000.0, 1_700_000_100.0)}) == 1
    assert store.fill_missing_times("c", {"/s/a.md": (1.0, 2.0)}) == 0  # never overwrites
    [hit] = store.search("c", query_dense=[1.0] * DIM, query_sparse=None, limit=1, mode=SearchMode.DENSE)
    assert _parse(hit.modified_at) == pytest.approx(1_700_000_000, abs=1)
    assert _parse(hit.indexed_at) == pytest.approx(1_700_000_100, abs=1)
    store.close()


def test_bootstrap_backfills_from_manifest(app, tmp_path):
    doc = tmp_path / "kb" / "a.md"
    doc.parent.mkdir()
    doc.write_text("delta content", encoding="utf-8")
    app.pipeline.index_path("kb", doc.parent)
    app.store._conn.execute("UPDATE chunks SET modified_at = NULL, indexed_at = NULL")
    assert _hit(app, "kb", "delta").modified_at is None
    app.bootstrap()
    assert _parse(_hit(app, "kb", "delta").modified_at) == pytest.approx(doc.stat().st_mtime, abs=1)


def test_qdrant_store_returns_timestamps():
    store = QdrantVectorStore(location=":memory:")
    store.ensure_collection("c", dense_dim=DIM)
    chunk = Chunk(id=Chunk.make_id("c", "a", "h", 0), text="eps", collection="c", source_path="a",
                  relative_path="a", content_type=ContentType.TEXT, chunk_index=0, file_hash="h",
                  modified_at=1_700_000_000.0, indexed_at=1_700_000_100.0)
    store.upsert([chunk], [[1.0] * DIM])
    [hit] = store.search("c", query_dense=[1.0] * DIM, query_sparse=None, limit=1, mode=SearchMode.DENSE)
    assert _parse(hit.modified_at) == pytest.approx(1_700_000_000, abs=1)
    store.close()
