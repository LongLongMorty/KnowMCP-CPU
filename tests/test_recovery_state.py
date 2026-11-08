"""Persistent intent state for interrupted path indexing."""

import sqlite3

from knowmcp.db_schema import INDEX_MIGRATIONS, migrate
from knowmcp.indexing.state import IndexState
from knowmcp.models import ContentType, IndexStats


def test_index_migration_preserves_manifest_and_creates_recovery_table(tmp_path):
    path = tmp_path / "manifest.db"
    db = sqlite3.connect(path)
    for migration in INDEX_MIGRATIONS[:2]:
        migration(db)
    db.execute("PRAGMA user_version=2")
    db.execute("INSERT INTO manifest VALUES ('kb','old.md','hash',1,'text',0,1,0)")
    db.commit()
    migrate(db, "index", INDEX_MIGRATIONS, backup_path=path)
    migrate(db, "index", INDEX_MIGRATIONS, backup_path=path)
    assert db.execute("SELECT file_hash FROM manifest").fetchone() == ("hash",)
    assert db.execute("SELECT COUNT(*) FROM index_recovery").fetchone() == (0,)
    db.close()


def test_recovery_intents_persist_fail_complete_and_delete_collection(tmp_path):
    path = tmp_path / "manifest.db"
    state = IndexState(path)
    state.begin_recovery("one", "kb", "C:/docs", is_directory=True,
                         include=["*.md"], exclude=["private/**"],
                         content_types=["markdown"], force=False, keep_synced=False,
                         base_path="C:/")
    state.begin_recovery("two", "kb", "C:/one.md", is_directory=False,
                         include=None, exclude=None, content_types=None,
                         force=True, keep_synced=None)
    state.fail_recovery("one", "source unavailable")
    state.close()

    state = IndexState(path)
    try:
        rows = {row["id"]: row for row in state.list_recoveries()}
        assert set(rows) == {"one", "two"}
        assert rows["one"]["include"] == ["*.md"]
        assert rows["one"]["exclude"] == ["private/**"]
        assert rows["one"]["content_types"] == ["markdown"]
        assert rows["one"]["keep_synced"] is False
        assert rows["one"]["base_path"] == "C:/"
        assert rows["one"]["error"] == "source unavailable"
        assert rows["two"]["force"] is True
        assert rows["two"]["keep_synced"] is None
        state.complete_recovery("one")
        assert [row["id"] for row in state.list_recoveries()] == ["two"]
        state.delete_collection_info("kb")
        assert state.list_recoveries() == []
    finally:
        state.close()


def test_deleting_document_cancels_recovery_for_containing_directory(app, tmp_path):
    root = tmp_path / "docs"
    root.mkdir()
    source = root / "one.md"
    source.write_text("alpha", encoding="utf-8")
    app.state.begin_recovery("one", "kb", str(root.resolve()), is_directory=True,
                             include=None, exclude=None, content_types=None,
                             force=False, keep_synced=False)
    app.pipeline.delete_document("kb", str(source.resolve()))
    assert app.state.list_recoveries() == []


def test_deleting_collection_cancels_pending_recovery(app, tmp_path):
    source = tmp_path / "one.md"
    source.write_text("alpha", encoding="utf-8")
    app.pipeline.ensure_collection("kb")
    app.state.begin_recovery("one", "kb", str(source.resolve()), is_directory=False,
                             include=None, exclude=None, content_types=None,
                             force=False, keep_synced=False)
    app.pipeline.delete_collection("kb")
    assert app.sync.recover_interrupted()["results"] == []
    assert "kb" not in app.store.list_collections()


def test_partial_failure_keeps_recovery_record(app, tmp_path, monkeypatch):
    source = tmp_path / "one.md"
    source.write_text("alpha", encoding="utf-8")
    monkeypatch.setattr(app.pipeline, "_index_path", lambda *a, **kw: IndexStats(
        collection="kb", errors=["parse failed"], failed_files=[{"source_path": str(source)}]
    ))
    assert app.pipeline.index_path("kb", source).errors == ["parse failed"]
    [pending] = app.state.list_recoveries()
    assert pending["status"] == "error" and "parse failed" in pending["error"]


def test_orphan_vectors_are_reported_without_deleting_them(app, tmp_path, caplog):
    root = tmp_path / "docs"
    root.mkdir()
    source = root / "one.md"
    source.write_text("alpha knowledge", encoding="utf-8")
    assert app.sync.index_and_register("kb", root).files_indexed == 1
    app.state.remove("kb", str(source.resolve()))
    before = app.store.count("kb")
    app.pipeline.heal_missing("kb", root)
    assert app.store.count("kb") == before
    assert "source has vectors but no manifest" in caplog.text


def test_equal_total_with_mixed_hashes_reindexes(app, tmp_path):
    root = tmp_path / "docs"
    root.mkdir()
    source = root / "one.md"
    source.write_text("alpha knowledge " * 100, encoding="utf-8")
    assert app.sync.index_and_register("kb", root).files_indexed == 1
    source_path = str(source.resolve())
    old_count = app.store.source_counts("kb")[source_path]
    assert old_count > 1
    with app.store._conn:
        app.store._conn.execute(
            "UPDATE chunks SET file_hash = ? WHERE rowid = "
            "(SELECT MIN(rowid) FROM chunks WHERE collection = ? AND source_path = ?)",
            ("other-version", "kb", source_path),
        )
    assert len(app.store.source_versions("kb")[source_path]) == 2
    result = app.sync.reconcile()["results"][0]
    assert result["healed"] == result["indexed"] == 1
    assert app.store.source_counts("kb")[source_path] == old_count
    assert len(app.store.source_versions("kb")[source_path]) == 1


def test_zero_chunk_manifest_is_not_treated_as_missing(app, tmp_path):
    root = tmp_path / "docs"
    root.mkdir()
    other = root / "other.md"
    other.write_text("other knowledge", encoding="utf-8")
    empty = root / "empty.md"
    empty.write_text("", encoding="utf-8")
    assert app.sync.index_and_register("kb", root).files_indexed >= 1
    stat = empty.stat()
    app.state.record("kb", str(empty.resolve()), "empty-hash", chunk_count=0,
                     content_type=ContentType.MARKDOWN, mtime=stat.st_mtime, size=0)
    assert app.pipeline.heal_missing("kb", root) == 0
    assert app.state.get_hash("kb", str(empty.resolve())) == "empty-hash"
