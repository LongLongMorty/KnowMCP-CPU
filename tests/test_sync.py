"""Folder sync: registration, reconcile of offline changes, self-heal, scheduling."""

from __future__ import annotations

import os
import threading
import time

import pytest

from knowmcp.app import App
from knowmcp.config import (
    EmbeddingSettings,
    IndexingSettings,
    OcrSettings,
    Settings,
    SyncSettings,
    WatchSettings,
    WatchTarget,
)
from knowmcp.models import ContentType


def _settings(tmp_path, **sync) -> Settings:
    return Settings(
        _env_file=None,
        data_dir=tmp_path / "data",
        embedding=EmbeddingSettings(provider="hashing", hash_dimension=64, cache_size=0),
        indexing=IndexingSettings(chunk_size=200, chunk_overlap=40, parse_in_subprocess=False),
        ocr=OcrSettings(enabled=False),
        sync=SyncSettings(**sync),
    )


@pytest.fixture
def app(tmp_path):
    instance = App(_settings(tmp_path))
    yield instance
    instance.close()


def _folder(tmp_path, files: dict[str, str]):
    root = tmp_path / "kb"
    root.mkdir(exist_ok=True)
    for name, text in files.items():
        (root / name).write_text(text, encoding="utf-8")
    return root


def _texts(app, collection="kb", query="alpha"):
    return " ".join(r.text for r in app.retrieval.search(collection, query, limit=20, rerank=False))


def _touch_later(path, text):
    """Rewrite and push mtime forward (some filesystems have coarse mtime)."""
    path.write_text(text, encoding="utf-8")
    later = time.time() + 5
    os.utime(path, (later, later))


def test_index_registers_folder_and_reconcile_applies_offline_changes(app, tmp_path):
    root = _folder(tmp_path, {"a.md": "alpha original text", "b.md": "beta text", "c.md": "gamma"})
    stats = app.sync.index_and_register("kb", root)
    assert stats.files_indexed == 3
    [source] = app.sync.sources()
    assert source["path"] == str(root.resolve()) and source["last_status"] == "ok"

    # Changes made "while the server was off": edit, delete, add.
    _touch_later(root / "a.md", "alpha EDITED text")
    (root / "b.md").unlink()
    (root / "d.md").write_text("delta new file", encoding="utf-8")

    report = app.sync.reconcile()
    [result] = report["results"]
    assert result["status"] == "ok"
    assert result["indexed"] == 2 and result["removed"] == 1
    sources = {s for s, _ in app.state.entries("kb")}
    assert {os.path.basename(s) for s in sources} == {"a.md", "c.md", "d.md"}
    assert "EDITED" in _texts(app) and "original" not in _texts(app)

    # Nothing changed -> nothing re-indexed.
    again = app.sync.reconcile()["results"][0]
    assert again["indexed"] == 0 and again["removed"] == 0


def test_keep_synced_false_and_single_files_are_not_registered(app, tmp_path):
    root = _folder(tmp_path, {"a.md": "alpha"})
    app.sync.index_and_register("kb", root, keep_synced=False)
    app.sync.index_and_register("kb", root / "a.md")
    assert app.sync.sources() == []


def test_reconcile_heals_files_whose_vectors_are_missing(app, tmp_path):
    root = _folder(tmp_path, {"a.md": "alpha text", "b.md": "beta text"})
    app.sync.index_and_register("kb", root)
    a = str((root / "a.md").resolve())
    app.store.delete_by_source("kb", a)  # manifest still says "indexed"
    result = app.sync.reconcile()["results"][0]
    assert result["healed"] == 1 and result["indexed"] == 1
    assert app.store.source_counts("kb")[a] > 0


def test_whole_collection_loss_is_not_silently_reembedded(app, tmp_path):
    root = _folder(tmp_path, {"a.md": "alpha text", "b.md": "beta text"})
    app.sync.index_and_register("kb", root)
    # Wholesale vector loss (e.g. deleted vectors.db) with the manifest intact.
    app.store.delete_collection("kb")
    app.store.ensure_collection(
        "kb", dense_dim=app.embedding.dimension, sparse=app.embedding.supports_sparse
    )
    result = app.sync.reconcile()["results"][0]
    assert result["healed"] == 0 and result["indexed"] == 0
    assert app.store.count("kb") == 0  # not re-embedded automatically
    # The manifest is preserved, so an explicit force re-index still works.
    app.pipeline.index_path("kb", root, force=True)
    assert app.store.count("kb") > 0


def test_missing_folder_keeps_vectors_and_reports(app, tmp_path):
    root = _folder(tmp_path, {"a.md": "alpha text"})
    app.sync.index_and_register("kb", root)
    renamed = root.rename(tmp_path / "unplugged")
    result = app.sync.reconcile()["results"][0]
    assert result["status"] == "missing"
    assert app.store.count("kb") > 0  # not pruned
    status = app.sync.status()["sources"][0]
    assert status["last_status"] == "missing" and "not found" in status["last_error"]
    assert app.health().sync["failing"][0]["status"] == "missing"
    renamed.rename(root)
    assert app.sync.reconcile()["results"][0]["status"] == "ok"


def test_delete_collection_unregisters_its_sources(app, tmp_path):
    root = _folder(tmp_path, {"a.md": "alpha"})
    app.sync.index_and_register("kb", root)
    app.pipeline.delete_collection("kb")
    assert app.sync.sources() == []
    assert app.sync.reconcile()["sources"] == 0  # does not resurrect "kb"
    assert "kb" not in app.store.list_collections()


def test_parse_failure_is_retried_on_next_reconcile(app, tmp_path, monkeypatch):
    root = _folder(tmp_path, {"a.md": "alpha text", "locked.md": "beta locked"})
    original = app.pipeline._build_work
    broken = {"on": True}

    def build(collection, base, candidate):
        if broken["on"] and candidate.file_path.name == "locked.md":
            raise PermissionError("file is open in another program")
        return original(collection, base, candidate)

    monkeypatch.setattr(app.pipeline, "_build_work", build)
    app.sync.index_and_register("kb", root)
    assert app.sync.sources()[0]["last_status"] == "partial"
    broken["on"] = False  # e.g. Word closed the file; the file itself is unchanged
    result = app.sync.reconcile()["results"][0]
    assert result["status"] == "ok" and result["indexed"] == 1


def test_bootstrap_registers_watch_targets_and_upload_folders(tmp_path):
    watched = _folder(tmp_path, {"a.md": "alpha"})
    settings = _settings(tmp_path)
    settings.watch = WatchSettings(targets=[WatchTarget(path=str(watched), collection="w")])
    instance = App(settings)
    try:
        upload = settings.corpus_dir / "docs"
        upload.mkdir(parents=True)
        instance.pipeline.ensure_collection("docs")
        (settings.corpus_dir / "orphan").mkdir()  # no such collection -> not registered
        instance.bootstrap()
        registered = {(s["collection"], s["path"]) for s in instance.sync.sources()}
        assert registered == {("w", str(watched.resolve())), ("docs", str(upload.resolve()))}
    finally:
        instance.close()


def test_scheduler_runs_on_startup_and_does_not_pile_up(tmp_path):
    instance = App(_settings(tmp_path, interval_minutes=0))
    try:
        root = _folder(tmp_path, {"a.md": "alpha"})
        instance.sync.register("kb", root)
        gate = threading.Event()
        runs = []
        original = instance.sync.reconcile

        def slow_reconcile(collection=None):
            runs.append(1)
            gate.wait(5)
            return original(collection)

        instance.sync.reconcile = slow_reconcile
        instance.sync.start()  # on_startup -> one scheduled run
        deadline = time.time() + 5
        while not runs and time.time() < deadline:
            time.sleep(0.01)
        assert runs == [1]
        # While it runs, one more may queue; further ticks are dropped.
        assert instance.sync.schedule() is not None
        assert instance.sync.schedule() is None
        gate.set()
        deadline = time.time() + 5
        while instance.sync.status()["last_run_at"] is None and time.time() < deadline:
            time.sleep(0.01)
        assert instance.sync.sources()[0]["last_status"] == "ok"
    finally:
        instance.close()


def test_sync_disabled_registers_nothing(tmp_path):
    instance = App(_settings(tmp_path, enabled=False))
    try:
        root = _folder(tmp_path, {"a.md": "alpha"})
        instance.sync.index_and_register("kb", root)
        assert instance.sync.sources() == []
        instance.sync.start()
        assert instance.sync.status()["next_run_at"] is None
    finally:
        instance.close()


def test_content_type_filter_is_kept_for_reconcile(app, tmp_path):
    root = _folder(tmp_path, {"a.md": "alpha", "b.txt": "alpha plain"})
    app.sync.index_and_register("kb", root, content_types=[ContentType.MARKDOWN])
    assert app.sync.sources()[0]["content_types"] == ["markdown"]
    (root / "c.txt").write_text("alpha more plain", encoding="utf-8")
    assert app.sync.reconcile()["results"][0]["indexed"] == 0
