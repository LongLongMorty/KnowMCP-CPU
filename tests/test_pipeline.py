from __future__ import annotations

import pytest

from knowmcp.app import App
from knowmcp.config import (
    EmbeddingSettings,
    IndexingSettings,
    OcrSettings,
    QdrantSettings,
    RetrievalSettings,
    Settings,
)
from knowmcp.embeddings.disk_cache import (
    DiskCachedEmbeddingProvider,
    EmbeddingDiskCache,
)
from knowmcp.embeddings.hashing import HashingEmbeddingProvider
from knowmcp.indexing import IndexPipeline, IndexState
from knowmcp.models import ContentType
from knowmcp.services.web import FetchedPage
from knowmcp.vectorstore.base import SearchMode
from knowmcp.vectorstore.qdrant_store import QdrantVectorStore


class _StubFetcher:
    def fetch(self, url: str) -> FetchedPage:
        html = (
            "<html><head><title>Web Doc</title></head><body>"
            "<h1>Knowledge</h1><p>KnowMCP web content about retrieval.</p>"
            "</body></html>"
        )
        return FetchedPage(url="https://example.com/doc", html=html)


def test_index_and_search(app, corpus):
    stats = app.pipeline.index_path("default", corpus)
    assert stats.files_indexed == 2
    assert stats.chunks_written >= 2
    assert not stats.errors

    results = app.retrieval.search("default", "local knowledge base for agents", limit=5)
    assert results
    assert "knowledge base" in results[0].text.lower()
    assert results[0].matched_by in {"hybrid", "dense", "sparse"}


def test_incremental_skips_unchanged(app, corpus):
    app.pipeline.index_path("default", corpus)
    second = app.pipeline.index_path("default", corpus)
    assert second.files_indexed == 0
    assert second.files_skipped == 2


def test_force_reindexes(app, corpus):
    app.pipeline.index_path("default", corpus)
    forced = app.pipeline.index_path("default", corpus, force=True)
    assert forced.files_indexed == 2


def test_index_path_reports_progress(app, corpus):
    events: list[tuple[int, int, str]] = []
    app.pipeline.index_path(
        "default", corpus, progress=lambda p, t, phase: events.append((p, t, phase))
    )
    assert events
    parses = [e for e in events if e[2] == "parse"]
    embeds = [e for e in events if e[2] == "embed"]
    assert parses and parses[-1] == (2, 2, "parse")
    assert embeds and embeds[-1][0] == embeds[-1][1] > 0


def test_index_windows_preserve_files_and_progress(app, corpus):
    # Force one file per window: batching must not drop files, lose stats, or
    # reset the cumulative "parse" progress back per window.
    app.settings.indexing.index_batch_files = 1
    app.settings.indexing.index_batch_bytes = 0
    events: list[tuple[int, int, str]] = []
    stats = app.pipeline.index_path(
        "windowed", corpus, progress=lambda p, t, phase: events.append((p, t, phase))
    )
    assert stats.files_indexed == 2
    assert stats.chunks_written > 0
    parses = [e for e in events if e[2] == "parse"]
    assert parses[-1] == (2, 2, "parse")
    assert len(app.store.source_counts("windowed")) == 2


def test_index_batch_limits_of_zero_disable_batching(app, corpus):
    app.settings.indexing.index_batch_files = 0
    app.settings.indexing.index_batch_bytes = 0
    stats = app.pipeline.index_path("unbatched", corpus)
    assert stats.files_indexed == 2


def test_task_manager_reports_progress():
    import time

    from knowmcp.tasks import TaskManager

    manager = TaskManager(max_workers=1)

    def job():
        manager.report(1, 4, "parse")
        manager.report(2, 4, "embed")
        return {"ok": True}

    task_id = manager.submit(job)
    deadline = time.time() + 5
    task = manager.get(task_id)
    while task["status"] not in {"done", "error"} and time.time() < deadline:
        time.sleep(0.01)
        task = manager.get(task_id)
    assert task["status"] == "done"
    assert task["progress"] == {
        "phase": "embed",
        "processed": 2,
        "total": 4,
        "percent": 50.0,
    }


def test_task_manager_report_outside_task_is_noop():
    from knowmcp.tasks import TaskManager

    TaskManager(max_workers=1).report(1, 2, "parse")  # must not raise


def test_removed_file_is_pruned(app, corpus):
    app.pipeline.index_path("default", corpus)
    (corpus / "cooking.md").unlink()
    stats = app.pipeline.index_path("default", corpus)
    assert stats.files_removed == 1
    results = app.retrieval.search("default", "pasta tomato sauce", limit=5)
    assert all("cooking.md" not in result.relative_path for result in results)


def test_indexing_single_files_keeps_siblings(app, tmp_path):
    root = tmp_path / "corpus"
    root.mkdir()
    (root / "a.md").write_text("# A\n\nalpha content here\n", encoding="utf-8")
    (root / "b.md").write_text("# B\n\nbeta content here\n", encoding="utf-8")

    app.pipeline.index_path("single", root / "a.md")
    app.pipeline.index_path("single", root / "b.md")

    assert app.pipeline.collection_stats("single")["files"] == 2


def test_indexing_single_binary_file_is_skipped(app, tmp_path):
    blob = tmp_path / "clip.mp4"
    blob.write_bytes(b"\x00\x00\x00\x18ftypmp42" + b"\x00" * 64)
    stats = app.pipeline.index_path("bin", blob)
    assert stats.files_indexed == 0
    assert stats.chunks_written == 0


def test_default_excludes_apply_to_top_level_dirs(app, tmp_path):
    root = tmp_path / "proj"
    (root / ".git").mkdir(parents=True)
    (root / "node_modules").mkdir()
    (root / "data").mkdir()
    (root / ".venv").mkdir()
    (root / "a.md").write_text("# A\n\nreal content\n", encoding="utf-8")
    (root / ".git" / "config").write_text("[core]\n", encoding="utf-8")
    (root / "node_modules" / "x.js").write_text("var a=1;\n", encoding="utf-8")
    (root / "data" / "y.md").write_text("# Y\n\njunk\n", encoding="utf-8")
    (root / ".venv" / "lib.py").write_text("import os\n", encoding="utf-8")

    stats = app.pipeline.index_path("proj", root)
    assert stats.files_indexed == 1  # only a.md survives the default excludes


def test_reindex_after_edit_has_no_stale_vectors(app, tmp_path):
    root = tmp_path / "c"
    root.mkdir()
    path = root / "a.md"
    path.write_text("# A\n\n" + "hello world " * 200, encoding="utf-8")
    app.pipeline.index_path("c", path)
    assert app.pipeline.collection_stats("c")["chunks"] > 1

    path.write_text("# A\n\nshort\n", encoding="utf-8")
    app.pipeline.index_path("c", path)
    stats = app.pipeline.collection_stats("c")
    assert stats["chunks"] == 1
    assert stats["vectors"] == 1  # old-hash points were replaced, no duplicates


def test_add_text_replaces_previous_source(app):
    app.pipeline.add_text("notes", "first version " * 100, source="s.txt")
    app.pipeline.add_text("notes", "second", source="s.txt")
    stats = app.pipeline.collection_stats("notes")
    assert stats["chunks"] == 1
    assert stats["vectors"] == 1


def test_identical_files_are_deduped(app, tmp_path):
    root = tmp_path / "d"
    root.mkdir()
    (root / "a.md").write_text("# A\n\nsame content\n", encoding="utf-8")
    (root / "b.md").write_text("# A\n\nsame content\n", encoding="utf-8")
    stats = app.pipeline.index_path("d", root)
    assert stats.files_indexed == 1
    assert stats.files_deduped == 1
    cs = app.pipeline.collection_stats("d")
    assert cs["files"] == 1
    assert cs["vectors"] == 1


def test_dedup_removes_stale_vectors_of_duplicate(app, tmp_path):
    root = tmp_path / "d"
    root.mkdir()
    (root / "a.md").write_text("# A\n\nALPHA unique\n", encoding="utf-8")
    b = root / "b.md"
    b.write_text("# B\n\nBETA different\n", encoding="utf-8")
    app.pipeline.index_path("d", root)
    assert app.pipeline.collection_stats("d")["vectors"] == 2

    b.write_text("# A\n\nALPHA unique\n", encoding="utf-8")  # now identical to a
    stats = app.pipeline.index_path("d", root)
    assert stats.files_deduped == 1
    cs = app.pipeline.collection_stats("d")
    assert cs["files"] == 1
    assert cs["vectors"] == 1  # stale vectors of the deduped file were removed


def test_dedup_rename_still_reindexes(app, tmp_path):
    root = tmp_path / "r"
    root.mkdir()
    original = root / "a.md"
    original.write_text("# A\n\ncontent\n", encoding="utf-8")
    app.pipeline.index_path("r", root)

    original.rename(root / "b.md")  # same content, new path, old gone
    stats = app.pipeline.index_path("r", root)
    assert stats.files_indexed == 1
    assert stats.files_removed == 1
    assert app.pipeline.collection_stats("r")["files"] == 1


def test_search_dedupes_identical_chunks(app):
    app.pipeline.add_text("s", "duplicate text here", source="a")
    app.pipeline.add_text("s", "duplicate text here", source="b")
    results = app.retrieval.search("s", "duplicate text here", limit=5)
    assert len(results) == 1


def test_search_across_dedupes_identical_chunks(app):
    app.pipeline.add_text("ca", "shared content across collections", source="x")
    app.pipeline.add_text("cb", "shared content across collections", source="y")
    results = app.retrieval.search_many(
        ["ca", "cb"], "shared content across collections", limit=5
    )
    assert len(results) == 1


def _retrieval_app(tmp_path, **retrieval):
    settings = Settings(
        _env_file=None,
        data_dir=tmp_path / "data",
        qdrant=QdrantSettings(location=":memory:"),
        embedding=EmbeddingSettings(provider="hashing", hash_dimension=256),
        indexing=IndexingSettings(chunk_size=120, chunk_overlap=20),
        ocr=OcrSettings(enabled=False),
        retrieval=RetrievalSettings(**retrieval),
    )
    return App(settings)


def test_min_score_filters_dense_results(tmp_path):
    app = _retrieval_app(tmp_path, min_score=0.99)
    try:
        app.pipeline.add_text("c", "apple banana cherry", source="a")
        assert app.retrieval.search(
            "c", "apple banana", limit=5, mode=SearchMode.DENSE
        ) == []
    finally:
        app.close()


def test_max_per_source_keeps_results_diverse(tmp_path):
    app = _retrieval_app(tmp_path, max_per_source=1)
    try:
        app.pipeline.add_text(
            "c", "\n\n".join(f"item{i} knowledge base" for i in range(10)), source="a"
        )
        app.pipeline.add_text(
            "c", "\n\n".join(f"thing{i} knowledge base" for i in range(10)), source="b"
        )
        results = app.retrieval.search(
            "c", "knowledge base", limit=6, mode=SearchMode.DENSE
        )
        sources = [r.source_path for r in results]
        assert len(sources) == len(set(sources))  # at most 1 per source
        assert set(sources) == {"a", "b"}  # diversity preserved across sources
    finally:
        app.close()


def test_bootstrap_with_embedding_preload(tmp_path):
    settings = Settings(
        _env_file=None,
        data_dir=tmp_path / "data",
        qdrant=QdrantSettings(location=":memory:"),
        embedding=EmbeddingSettings(
            provider="hashing", hash_dimension=64, preload=True
        ),
        ocr=OcrSettings(enabled=False),
    )
    instance = App(settings)
    try:
        instance.bootstrap()  # preload path must not raise
    finally:
        instance.close()


def test_max_chunks_per_file_truncates(tmp_path):
    settings = Settings(
        _env_file=None,
        data_dir=tmp_path / "data",
        qdrant=QdrantSettings(location=":memory:"),
        embedding=EmbeddingSettings(provider="hashing", hash_dimension=64),
        indexing=IndexingSettings(
            chunk_size=50, chunk_overlap=10, max_chunks_per_file=3
        ),
        ocr=OcrSettings(enabled=False),
    )
    instance = App(settings)
    try:
        root = tmp_path / "big"
        root.mkdir()
        (root / "long.txt").write_text("段落内容。" * 100, encoding="utf-8")
        stats = instance.pipeline.index_path("big", root)
        assert stats.chunks_written == 3
        assert any("truncated" in err for err in stats.errors)
    finally:
        instance.close()


def test_allowed_roots_restrict_index_path(tmp_path):
    ok = tmp_path / "ok"
    ok.mkdir()
    (ok / "a.md").write_text("# A\n\nhello world\n", encoding="utf-8")
    settings = Settings(
        _env_file=None,
        data_dir=tmp_path / "data",
        qdrant=QdrantSettings(location=":memory:"),
        embedding=EmbeddingSettings(provider="hashing", hash_dimension=128),
        indexing=IndexingSettings(
            chunk_size=200, chunk_overlap=40, allowed_roots=[str(ok)]
        ),
    )
    instance = App(settings)
    try:
        assert instance.pipeline.index_path("c", ok).files_indexed == 1
        bad = tmp_path / "bad"
        bad.mkdir()
        (bad / "b.md").write_text("x\n", encoding="utf-8")
        with pytest.raises(ValueError):
            instance.pipeline.index_path("c", bad)
    finally:
        instance.close()


def test_add_text_and_delete_document(app):
    count = app.pipeline.add_text(
        "notes", "MCP is the Model Context Protocol.", source="mcp.md"
    )
    assert count == 1
    results = app.retrieval.search("notes", "Model Context Protocol", limit=3)
    assert results
    app.pipeline.delete_document("notes", "mcp.md")
    assert app.pipeline.collection_stats("notes")["vectors"] == 0


def test_collection_stats(app, corpus):
    app.pipeline.index_path("docs", corpus)
    stats = app.pipeline.collection_stats("docs")
    assert stats["files"] == 2
    assert stats["chunks"] >= 2
    assert stats["vectors"] >= 2


def test_index_html_file(app, corpus):
    pytest.importorskip("bs4")
    (corpus / "page.html").write_text(
        "<html><head><title>Site</title></head><body>"
        "<h1>Topic</h1><p>KnowMCP indexes html pages.</p></body></html>",
        encoding="utf-8",
    )
    stats = app.pipeline.index_path("default", corpus)
    assert stats.files_indexed == 3
    results = app.retrieval.search(
        "default", "html pages", content_types=[ContentType.WEB]
    )
    assert results
    assert results[0].content_type is ContentType.WEB


def test_add_url(app, monkeypatch):
    monkeypatch.setattr(app.pipeline, "_fetcher", _StubFetcher())
    count = app.pipeline.add_url("web", "https://example.com/doc")
    assert count >= 1
    results = app.retrieval.search("web", "KnowMCP web content retrieval")
    assert results
    assert results[0].content_type is ContentType.WEB
    assert results[0].source_path == "https://example.com/doc"


def test_search_with_filter_expression(app, corpus):
    app.pipeline.index_path("default", corpus)
    app.pipeline.add_text(
        "default",
        "def main():\n    return 1\n",
        source="snippet.py",
        content_type=ContentType.CODE,
    )

    markdown = app.retrieval.search(
        "default", "knowledge base", filter_expr="type=markdown"
    )
    assert markdown
    assert all(result.content_type is ContentType.MARKDOWN for result in markdown)

    code = app.retrieval.search("default", "return", filter_expr="type=code")
    assert code
    assert all(result.content_type is ContentType.CODE for result in code)


def test_search_many_across_collections(app, corpus):
    app.pipeline.index_path("col_a", corpus)
    app.pipeline.add_text(
        "col_b", "KnowMCP multi collection retrieval", source="b.txt"
    )
    results = app.retrieval.search_many(
        ["col_a", "col_b"], "multi collection retrieval", limit=5
    )
    assert results
    collections = {result.collection for result in results}
    assert collections.issubset({"col_a", "col_b"})
    assert "col_b" in collections


def test_concurrent_indexing(tmp_path):
    settings = Settings(
        _env_file=None,
        data_dir=tmp_path / "data",
        qdrant=QdrantSettings(location=":memory:"),
        embedding=EmbeddingSettings(provider="hashing", hash_dimension=256),
        indexing=IndexingSettings(chunk_size=200, chunk_overlap=40, max_workers=4),
    )
    app = App(settings)
    try:
        root = tmp_path / "code"
        root.mkdir()
        for index in range(12):
            (root / f"m{index}.py").write_text(
                f"def func_{index}(x):\n    return x + {index}\n", encoding="utf-8"
            )
        stats = app.pipeline.index_path("code", root)
        assert stats.files_indexed == 12
        assert not stats.errors
        assert app.retrieval.search("code", "func_3", limit=3)
    finally:
        app.close()


class _CountingFullProvider(HashingEmbeddingProvider):
    def __init__(self) -> None:
        super().__init__(dimension=64)
        self.texts_embedded = 0

    def embed_documents_full(self, texts):
        self.texts_embedded += len(texts)
        return super().embed_documents_full(texts)


def _counting_pipeline(tmp_path):
    settings = Settings(
        _env_file=None,
        data_dir=tmp_path / "data",
        qdrant=QdrantSettings(location=":memory:"),
        embedding=EmbeddingSettings(
            provider="hashing", hash_dimension=64, cache_size=0
        ),
        indexing=IndexingSettings(chunk_size=200, chunk_overlap=0),
        ocr=OcrSettings(enabled=False),
    )
    counting = _CountingFullProvider()
    cache = EmbeddingDiskCache(
        settings.data_dir / "embedding_cache.db", fingerprint="test"
    )
    embedding = DiskCachedEmbeddingProvider(counting, cache=cache)
    store = QdrantVectorStore(location=":memory:")
    state = IndexState(settings.manifest_path)
    pipeline = IndexPipeline(settings, embedding, store, state)
    return pipeline, counting, embedding, state, store


def test_unchanged_stat_fast_path_and_reuse(tmp_path):
    pipeline, counting, embedding, state, store = _counting_pipeline(tmp_path)
    try:
        root = tmp_path / "corpus"
        root.mkdir()
        names = ["apple", "banana", "cherry", "durian", "elderberry", "fig"]
        body = "\n\n".join(f"# {n}\n\n{n} " + "knowledge " * 20 for n in names)
        path = root / "doc.md"
        path.write_text(body, encoding="utf-8")

        first = pipeline.index_path("c", root)
        assert first.files_indexed == 1
        n1 = counting.texts_embedded
        assert n1 >= 6  # roughly one chunk per paragraph

        # Unchanged: (size, mtime) fast path skips without reading or embedding.
        second = pipeline.index_path("c", root)
        assert second.files_skipped == 1
        assert counting.texts_embedded == n1

        # Append a paragraph: only the new chunk is embedded, the rest are
        # served from the disk cache.
        path.write_text(
            body + "\n\n# newgrape\n\ngrape " + "juice " * 20, encoding="utf-8"
        )
        third = pipeline.index_path("c", root)
        assert third.files_indexed == 1
        delta = counting.texts_embedded - n1
        assert 0 < delta < n1
    finally:
        embedding.close()
        state.close()
        store.close()


def test_index_state_stat_helpers(tmp_path):
    state = IndexState(tmp_path / "manifest.db")
    try:
        assert not state.is_unchanged_by_stat("c", "a.md", 10, 1.0)
        state.record(
            "c",
            "a.md",
            "hash1",
            chunk_count=1,
            content_type=ContentType.TEXT,
            mtime=1.0,
            size=10,
        )
        assert state.is_unchanged_by_stat("c", "a.md", 10, 1.0)
        assert not state.is_unchanged_by_stat("c", "a.md", 11, 1.0)
        assert not state.is_unchanged_by_stat("c", "a.md", 10, 2.0)
        state.update_stat("c", "a.md", 12, 2.0)
        assert state.is_unchanged_by_stat("c", "a.md", 12, 2.0)
        assert state.get_hash("c", "a.md") == "hash1"  # hash untouched
    finally:
        state.close()


def test_max_limit_caps_result_count(tmp_path):
    app = _retrieval_app(tmp_path, max_limit=2)
    try:
        for index in range(6):
            app.pipeline.add_text(
                "c", f"unique item {index} about the knowledge base", source=f"s{index}"
            )
        results = app.retrieval.search(
            "c", "knowledge base", limit=10, mode=SearchMode.DENSE
        )
        assert 0 < len(results) <= 2
    finally:
        app.close()


def test_response_char_budget_truncates_and_drops(tmp_path):
    app = _retrieval_app(tmp_path, max_response_chars=60)
    try:
        app.pipeline.add_text("c", "knowledge base " * 50, source="a")
        results = app.retrieval.search(
            "c", "knowledge base", limit=5, mode=SearchMode.DENSE
        )
        assert results
        assert sum(len(result.text) for result in results) <= 60
        assert any(result.truncated for result in results)
    finally:
        app.close()
