from __future__ import annotations

from knowmcp.app import App
from knowmcp.config import (
    EmbeddingSettings,
    IndexingSettings,
    OcrSettings,
    QdrantSettings,
    Settings,
)


def _settings(tmp_path, **indexing) -> Settings:
    return Settings(
        _env_file=None,
        data_dir=tmp_path / "data",
        qdrant=QdrantSettings(location=":memory:"),
        embedding=EmbeddingSettings(provider="hashing", hash_dimension=64),
        indexing=IndexingSettings(
            chunk_size=200,
            chunk_overlap=0,
            parse_in_subprocess=True,
            **indexing,
        ),
        ocr=OcrSettings(enabled=False),
    )


def test_subprocess_parse_indexes_file(tmp_path):
    app = App(_settings(tmp_path))
    try:
        root = tmp_path / "c"
        root.mkdir()
        (root / "a.md").write_text(
            "# A\n\nsubprocess parse runs in a worker\n", encoding="utf-8"
        )
        stats = app.pipeline.index_path("c", root)
        assert stats.files_indexed == 1
        assert not stats.errors
        assert app.pipeline.collection_stats("c")["chunks"] >= 1
    finally:
        app.close()


def test_subprocess_parse_timeout_is_contained(tmp_path):
    app = App(_settings(tmp_path, parse_timeout=0.0, parse_timeout_per_mb=0.0))
    try:
        root = tmp_path / "c"
        root.mkdir()
        (root / "a.md").write_text("# A\n\nwill time out\n", encoding="utf-8")
        stats = app.pipeline.index_path("c", root)
        assert stats.files_indexed == 0
        assert any("timed out" in err for err in stats.errors)
    finally:
        app.close()
