"""Local SQLite interruption experiments using disposable data only."""

import hashlib
import json
import os
import sqlite3
import subprocess
import sys
import time
from pathlib import Path

import pytest

from knowmcp.app import App
from knowmcp.config import EmbeddingSettings, IndexingSettings, OcrSettings, Settings


def _settings(tmp_path):
    return Settings(
        _env_file=None,
        data_dir=tmp_path / "data",
        embedding=EmbeddingSettings(provider="hashing", hash_dimension=64, cache_size=0),
        indexing=IndexingSettings(
            chunk_size=200, chunk_overlap=40, batch_size=2, parse_in_subprocess=False
        ),
        ocr=OcrSettings(enabled=False),
    )


def _snapshot(tmp_path, source):
    with sqlite3.connect(tmp_path / "data" / "vectors.db") as db:
        rows = db.execute(
            "SELECT file_hash, chunk_index, text FROM chunks "
            "WHERE collection = ? AND source_path = ? ORDER BY file_hash, chunk_index",
            ("kb", str(source.resolve())),
        ).fetchall()
    with sqlite3.connect(tmp_path / "data" / "manifest.db") as db:
        manifest = db.execute(
            "SELECT file_hash, chunk_count FROM manifest WHERE collection = ? AND source_path = ?",
            ("kb", str(source.resolve())),
        ).fetchone()
    return rows, manifest


def test_baseline_update_survives_reopening(tmp_path):
    root = tmp_path / "corpus"
    root.mkdir()
    source = root / "source.md"
    other = root / "other.md"
    source.write_text("oldmarker alpha " * 100, encoding="utf-8")
    other.write_text("othermarker stable content", encoding="utf-8")
    app = App(_settings(tmp_path))
    try:
        assert app.sync.index_and_register("kb", root).files_indexed == 2
        updated = "newmarker beta " * 140
        source.write_text(updated, encoding="utf-8")
        future = time.time() + 5
        os.utime(source, (future, future))
        assert app.sync.reconcile()["results"][0]["indexed"] == 1
    finally:
        app.close()

    rows, manifest = _snapshot(tmp_path, source)
    expected = hashlib.sha256(updated.encode()).hexdigest()
    assert len(rows) > 2
    assert {row[0] for row in rows} == {expected}
    assert manifest == (expected, len(rows))
    reopened = App(_settings(tmp_path))
    try:
        texts = " ".join(
            r.text for r in reopened.retrieval.search("kb", "newmarker", limit=20, rerank=False)
        )
        assert "newmarker" in texts
        assert "oldmarker" not in texts
        assert _snapshot(tmp_path, other)[0]
    finally:
        reopened.close()


def _interrupt_child(tmp_path, stage, mode="single"):
    app = App(_settings(tmp_path))
    marker = tmp_path / "reached"
    source = str((tmp_path / "corpus" / "source.md").resolve())

    def pause():
        marker.write_text(stage, encoding="utf-8")
        while True:
            time.sleep(1)

    if stage in {"first_batch", "all_batches"}:
        original = app.store.upsert
        calls = 0

        def wrapped(*args, **kwargs):
            nonlocal calls
            result = original(*args, **kwargs)
            calls += 1
            if stage == "first_batch" and calls == 1:
                pause()
            return result

        app.store.upsert = wrapped
        if stage == "all_batches":
            original_delete = app.store.delete_stale_by_source

            def before_delete(*args, **kwargs):
                pause()
                return original_delete(*args, **kwargs)

            app.store.delete_stale_by_source = before_delete
    elif stage == "old_deleted":
        original = app.store.delete_stale_by_source

        def after_delete(*args, **kwargs):
            result = original(*args, **kwargs)
            pause()
            return result

        app.store.delete_stale_by_source = after_delete
    else:
        original = app.state.record

        def after_record(*args, **kwargs):
            result = original(*args, **kwargs)
            if args[1] == source:
                pause()
            return result

        app.state.record = after_record
    if mode == "initial_directory":
        app.sync.index_and_register("kb", tmp_path / "corpus")
    elif mode == "one_time_directory":
        app.sync.index_and_register("kb", tmp_path / "corpus", keep_synced=False)
    elif mode == "recovery":
        app.sync.recover_interrupted()
    elif mode == "forced":
        app.pipeline.index_path("kb", source, force=True)
    else:
        app.pipeline.index_path("kb", source)
    raise RuntimeError("indexing ended without reaching the requested interruption")


def _kill_at(tmp_path, stage, mode="single"):
    process = subprocess.Popen([sys.executable, __file__, str(tmp_path), stage, mode])
    try:
        deadline = time.monotonic() + 30
        while not (tmp_path / "reached").exists() and time.monotonic() < deadline:
            assert process.poll() is None, "child exited before the interruption point"
            time.sleep(0.05)
        assert (tmp_path / "reached").exists(), "child did not reach interruption point"
    finally:
        process.kill()
        process.wait(timeout=10)
    assert process.returncode != 0


@pytest.mark.parametrize("stage", ["first_batch", "all_batches", "old_deleted", "manifest"])
@pytest.mark.parametrize("same_size", [False, True], ids=["different-size", "same-size"])
def test_interrupted_update_reconcile(tmp_path, stage, same_size):
    root = tmp_path / "corpus"
    root.mkdir()
    source = root / "source.md"
    other = root / "other.md"
    old = "oldmarker alpha " * 100
    new = ("newmarker bravo " * (100 if same_size else 140))
    source.write_text(old, encoding="utf-8")
    other.write_text("stable othermarker", encoding="utf-8")
    app = App(_settings(tmp_path))
    try:
        assert app.sync.index_and_register("kb", root).files_indexed == 2
    finally:
        app.close()
    source.write_text(new, encoding="utf-8")
    future = time.time() + 5
    os.utime(source, (future, future))
    _kill_at(tmp_path, stage)
    before, manifest_before = _snapshot(tmp_path, source)
    app = App(_settings(tmp_path))
    try:
        before_search = [r.text for r in app.retrieval.search("kb", "newmarker", limit=20, rerank=False)]
        first = app.sync.reconcile()["results"][0]
        after, manifest_after = _snapshot(tmp_path, source)
        after_search = [r.text for r in app.retrieval.search("kb", "newmarker", limit=20, rerank=False)]
        second = app.sync.reconcile()["results"][0]
        again, manifest_again = _snapshot(tmp_path, source)
        print(json.dumps({"stage": stage, "same_size": same_size,
                          "before_hashes": sorted({r[0] for r in before}),
                          "before_count": len(before), "manifest_before": manifest_before,
                          "before_old": any("oldmarker" in x for x in before_search),
                          "before_new": any("newmarker" in x for x in before_search),
                          "after_hashes": sorted({r[0] for r in after}),
                          "after_count": len(after), "manifest_after": manifest_after,
                          "after_old": any("oldmarker" in x for x in after_search),
                          "after_new": any("newmarker" in x for x in after_search),
                          "first": first, "second": second}, ensure_ascii=False, default=str))
        expected = hashlib.sha256(new.encode()).hexdigest()
        assert len(after) == (10 if same_size else 14)
        assert [row[1] for row in after] == list(range(len(after)))
        assert {r[0] for r in after} == {expected}
        assert manifest_after == (expected, len(after))
        assert any("newmarker" in x for x in after_search)
        assert not any("oldmarker" in x for x in after_search)
        assert (after, manifest_after) == (again, manifest_again)
        assert _snapshot(tmp_path, other)[0]
    finally:
        app.close()


def test_startup_sync_recovers_after_first_batch(tmp_path):
    root = tmp_path / "corpus"
    root.mkdir()
    source = root / "source.md"
    source.write_text("oldmarker alpha " * 100, encoding="utf-8")
    (root / "other.md").write_text("othermarker", encoding="utf-8")
    app = App(_settings(tmp_path))
    try:
        assert app.sync.index_and_register("kb", root).files_indexed == 2
    finally:
        app.close()
    new = "newmarker bravo " * 140
    source.write_text(new, encoding="utf-8")
    future = time.time() + 5
    os.utime(source, (future, future))
    _kill_at(tmp_path, "first_batch")
    app = App(_settings(tmp_path))
    try:
        app.sync.start()
        deadline = time.monotonic() + 20
        while app.sync.status()["last_run_at"] is None and time.monotonic() < deadline:
            time.sleep(0.05)
        assert app.sync.status()["last_run_at"] is not None
        assert app.sync.sources()[0]["last_status"] == "ok"
        rows, manifest = _snapshot(tmp_path, source)
        expected = hashlib.sha256(new.encode()).hexdigest()
        assert len(rows) == 14
        assert [row[1] for row in rows] == list(range(14))
        assert {row[0] for row in rows} == {expected}
        assert manifest == (expected, len(rows))
        texts = " ".join(r.text for r in app.retrieval.search("kb", "newmarker", limit=20, rerank=False))
        assert "newmarker" in texts and "oldmarker" not in texts
    finally:
        app.close()


@pytest.mark.parametrize("mode", ["initial_directory", "single"])
def test_unregistered_source_requires_manual_retry(tmp_path, mode):
    root = tmp_path / "corpus"
    root.mkdir()
    source = root / "source.md"
    source.write_text("newmarker bravo " * 140, encoding="utf-8")
    _kill_at(tmp_path, "first_batch", mode)
    rows, manifest = _snapshot(tmp_path, source)
    assert len(rows) == 2 and manifest is None
    app = App(_settings(tmp_path))
    try:
        assert app.sync.sources() == []
        assert app.sync.reconcile()["sources"] == 0
        assert _snapshot(tmp_path, source) == (rows, manifest)
        target = root if mode == "initial_directory" else source
        assert app.sync.index_and_register("kb", target).files_indexed == 1
        after, manifest = _snapshot(tmp_path, source)
        expected = hashlib.sha256(source.read_bytes()).hexdigest()
        assert len(after) == 14
        assert {row[0] for row in after} == {expected}
        assert manifest == (expected, len(after))
        print(f"mode={mode} partial_before=2 sources=0 manual_retry_chunks={len(after)}")
    finally:
        app.close()


def test_force_interrupted_same_stat_repairs_manifest_mismatch(tmp_path):
    root = tmp_path / "corpus"
    root.mkdir()
    source = root / "source.md"
    old = "oldmarker alpha " * 100
    new = "newmarker bravo " * 100
    assert len(old.encode()) == len(new.encode())
    source.write_text(old, encoding="utf-8")
    (root / "other.md").write_text("othermarker", encoding="utf-8")
    app = App(_settings(tmp_path))
    try:
        assert app.sync.index_and_register("kb", root).files_indexed == 2
    finally:
        app.close()
    old_stat = source.stat()
    source.write_text(new, encoding="utf-8")
    os.utime(source, ns=(old_stat.st_atime_ns, old_stat.st_mtime_ns))
    assert source.stat().st_mtime_ns == old_stat.st_mtime_ns
    _kill_at(tmp_path, "old_deleted", "forced")
    before, manifest_before = _snapshot(tmp_path, source)
    app = App(_settings(tmp_path))
    try:
        result = app.sync.reconcile()["results"][0]
        after, manifest_after = _snapshot(tmp_path, source)
        old_hash = hashlib.sha256(old.encode()).hexdigest()
        new_hash = hashlib.sha256(new.encode()).hexdigest()
        assert len(before) == len(after) == 10
        assert {row[0] for row in after} == {new_hash}
        assert manifest_before == (old_hash, 10)
        assert manifest_after == (new_hash, 10)
        assert result["healed"] == 1 and result["indexed"] == 1
        print(f"same_stat before_manifest={manifest_before} after_manifest={manifest_after} "
              f"vector_hash={new_hash} healed={result['healed']} indexed={result['indexed']}")
        assert app.pipeline.index_path("kb", source, force=True).files_indexed == 1
        repaired, repaired_manifest = _snapshot(tmp_path, source)
        assert {row[0] for row in repaired} == {new_hash}
        assert repaired_manifest == (new_hash, len(repaired))
    finally:
        app.close()


@pytest.mark.parametrize("mode", ["initial_directory", "one_time_directory", "single"])
@pytest.mark.parametrize("stage", ["first_batch", "all_batches", "old_deleted", "manifest"])
def test_startup_recovers_unregistered_interrupted_operation(tmp_path, mode, stage):
    root = tmp_path / "corpus"
    root.mkdir()
    source = root / "source.md"
    source.write_text("newmarker bravo " * 140, encoding="utf-8")
    _kill_at(tmp_path, stage, mode)
    settings = _settings(tmp_path)
    settings.sync.enabled = False
    settings.sync.on_startup = False
    app = App(settings)
    try:
        assert len(app.state.list_recoveries()) == 1
        app.sync.start()
        deadline = time.monotonic() + 20
        while app.state.list_recoveries() and time.monotonic() < deadline:
            time.sleep(0.05)
        assert app.state.list_recoveries() == []
        assert app.sync.recover_interrupted()["results"] == []
        rows, manifest = _snapshot(tmp_path, source)
        assert len(rows) == 14
        assert manifest == (hashlib.sha256(source.read_bytes()).hexdigest(), 14)
        assert len(app.sync.sources()) == (1 if mode == "initial_directory" else 0)
    finally:
        app.close()


def test_missing_source_recovery_is_retained(tmp_path):
    root = tmp_path / "corpus"
    root.mkdir()
    source = root / "source.md"
    source.write_text("newmarker bravo " * 140, encoding="utf-8")
    _kill_at(tmp_path, "first_batch")
    source.unlink()
    app = App(_settings(tmp_path))
    try:
        result = app.sync.recover_interrupted()
        assert result["results"][0]["errors"]
        [pending] = app.state.list_recoveries()
        assert pending["status"] == "error" and pending["error"]
        assert app.sync.status()["recoveries"][0]["status"] == "error"
        source.write_text("newmarker bravo " * 140, encoding="utf-8")
        app.sync.recover_interrupted()
        assert app.state.list_recoveries() == []
    finally:
        app.close()


def test_recovery_can_be_interrupted_twice(tmp_path):
    root = tmp_path / "corpus"
    root.mkdir()
    source = root / "source.md"
    source.write_text("newmarker bravo " * 140, encoding="utf-8")
    _kill_at(tmp_path, "first_batch")
    (tmp_path / "reached").unlink()
    _kill_at(tmp_path, "first_batch", "recovery")
    app = App(_settings(tmp_path))
    try:
        assert len(app.state.list_recoveries()) == 1
        app.sync.recover_interrupted()
        assert app.state.list_recoveries() == []
        rows, manifest = _snapshot(tmp_path, source)
        assert len(rows) == 14
        assert manifest == (hashlib.sha256(source.read_bytes()).hexdigest(), 14)
    finally:
        app.close()


if __name__ == "__main__":
    _interrupt_child(Path(sys.argv[1]), sys.argv[2], sys.argv[3])
