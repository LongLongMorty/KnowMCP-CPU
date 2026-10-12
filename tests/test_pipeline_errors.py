"""Index failure handling: parse errors are per file, store errors keep committed files."""

from __future__ import annotations

import pytest

from knowmcp.config import (
    EmbeddingSettings,
    IndexingSettings,
    OcrSettings,
    QdrantSettings,
    Settings,
)
from knowmcp.embeddings.hashing import HashingEmbeddingProvider
from knowmcp.indexing import IndexPipeline, IndexState
from knowmcp.vectorstore.qdrant_store import QdrantVectorStore


def _pipeline(tmp_path, embedding, workers=2):
    settings = Settings(
        _env_file=None,
        data_dir=tmp_path / "data",
        qdrant=QdrantSettings(location=":memory:"),
        embedding=EmbeddingSettings(provider="hashing", hash_dimension=64, cache_size=0),
        indexing=IndexingSettings(chunk_size=200, chunk_overlap=0, max_workers=workers),
        ocr=OcrSettings(enabled=False),
    )
    store = QdrantVectorStore(location=":memory:")
    state = IndexState(settings.manifest_path)
    return IndexPipeline(settings, embedding, store, state), state, store


def _corpus(tmp_path, names):
    root = tmp_path / "corpus"
    root.mkdir()
    for name in names:
        (root / f"{name}.md").write_text(f"# {name}\n\n{name} content " * 5, encoding="utf-8")
    return root


def test_parse_error_is_per_file(tmp_path, monkeypatch):
    pipeline, state, store = _pipeline(tmp_path, HashingEmbeddingProvider(dimension=64))
    original = pipeline._build_work

    def build(collection, root, candidate):
        if candidate.file_path.stem == "broken":
            raise ValueError("cannot parse")
        return original(collection, root, candidate)

    monkeypatch.setattr(pipeline, "_build_work", build)
    try:
        stats = pipeline.index_path("c", _corpus(tmp_path, ["a", "broken", "b", "c"]))
        assert stats.files_indexed == 3
        assert len(stats.errors) == 1 and "cannot parse" in stats.errors[0]
        assert state.get_hash("c", str(tmp_path / "corpus" / "broken.md")) is None
    finally:
        pipeline.close()
        state.close()
        store.close()


def test_store_error_aborts_and_keeps_completed_files(tmp_path):
    class FailSecond(HashingEmbeddingProvider):
        calls = 0

        def embed_documents_full(self, texts):
            FailSecond.calls += 1
            if FailSecond.calls == 2:
                raise RuntimeError("model crashed")
            return super().embed_documents_full(texts)

    pipeline, state, store = _pipeline(tmp_path, FailSecond(dimension=64), workers=1)
    root = _corpus(tmp_path, ["a", "b", "c"])
    try:
        with pytest.raises(RuntimeError, match="model crashed"):
            pipeline.index_path("c", root)
        recorded = [n for n in "abc" if state.get_hash("c", str(root / f"{n}.md"))]
        # The file stored before the crash is committed; nothing after it is.
        assert len(recorded) == 1
    finally:
        pipeline.close()
        state.close()
        store.close()
