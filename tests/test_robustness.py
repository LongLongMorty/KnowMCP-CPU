from __future__ import annotations

import pytest
from starlette.testclient import TestClient

from knowmcp.tasks import TaskManager
from knowmcp.webui import create_web_app


def _folder(tmp_path, name="docs"):
    root = tmp_path / name
    root.mkdir()
    return root


# ---------------------------------------------------------------- unsupported


def test_unsupported_files_are_reported_not_dropped(app, tmp_path):
    root = _folder(tmp_path)
    (root / "note.txt").write_text("hello knowledge", encoding="utf-8")
    (root / "movie.mp4").write_bytes(b"\x00\x01\x02")
    (root / "blob.xyz").write_bytes(b"\x00\x00binary\x00")
    stats = app.pipeline.index_path("files", root)
    assert stats.files_indexed == 1
    codes = {i["source_path"]: i["code"] for i in stats.skipped_files}
    assert codes[str(root / "movie.mp4")] == "unsupported_type"
    assert codes[str(root / "blob.xyz")] == "unsupported_type"
    assert stats.files_skipped == 2
    assert not stats.errors


def test_folder_with_only_unsupported_files_is_an_error(app, tmp_path):
    root = _folder(tmp_path)
    (root / "a.zip").write_bytes(b"PK\x03\x04")
    (root / "b.exe").write_bytes(b"MZ\x00\x00")
    stats = app.pipeline.index_path("files", root)
    assert stats.files_indexed == 0
    assert stats.errors and "未找到可导入的文件" in stats.errors[0]


def test_single_unsupported_file_is_reported(app, tmp_path):
    target = tmp_path / "clip.mov"
    target.write_bytes(b"\x00\x00")
    stats = app.pipeline.index_path("files", target)
    assert stats.skipped_files[0]["code"] == "unsupported_type"
    assert stats.errors


def test_unknown_text_extension_is_still_indexed(app, tmp_path):
    root = _folder(tmp_path)
    (root / "notes.weird").write_text("plain readable text", encoding="utf-8")
    stats = app.pipeline.index_path("files", root)
    assert stats.files_indexed == 1
    assert not stats.skipped_files


def test_unsupported_listing_is_capped(app, tmp_path, monkeypatch):
    from knowmcp.indexing import pipeline as module

    monkeypatch.setattr(module, "MAX_UNSUPPORTED_LISTED", 3)
    root = _folder(tmp_path)
    (root / "ok.txt").write_text("keep me", encoding="utf-8")
    for n in range(6):
        (root / f"v{n}.mp4").write_bytes(b"\x00")
    stats = app.pipeline.index_path("files", root)
    assert stats.files_skipped == 6
    assert len(stats.skipped_files) == 4  # 3 listed + 1 summary
    assert "另有 3 个" in stats.skipped_files[-1]["message"]


# ------------------------------------------------------------- folder limits


def test_too_many_files_is_refused_before_indexing(app, tmp_path):
    root = _folder(tmp_path)
    for n in range(6):
        (root / f"f{n}.txt").write_text(f"doc {n}", encoding="utf-8")
    app.settings.indexing.max_scan_files = 5
    stats = app.pipeline.index_path("files", root)
    assert stats.files_indexed == 0
    assert stats.failed_files[0]["code"] == "folder_too_large"
    assert stats.failed_files[0]["retryable"] is False
    assert "MAX_SCAN_FILES" in stats.failed_files[0]["hint"]
    assert app.store.source_counts("files") in ({}, None)


def test_total_bytes_limit(app, tmp_path):
    root = _folder(tmp_path)
    for n in range(3):
        (root / f"f{n}.txt").write_text("x" * 400, encoding="utf-8")
    app.settings.indexing.max_scan_bytes = 1000
    stats = app.pipeline.index_path("files", root)
    assert stats.failed_files[0]["code"] == "folder_too_large"
    assert stats.files_indexed == 0


def test_entry_limit_bounds_the_walk(app, tmp_path):
    root = _folder(tmp_path)
    for n in range(8):
        (root / f"f{n}.txt").write_text(f"doc {n}", encoding="utf-8")
    app.settings.indexing.max_scan_entries = 5
    stats = app.pipeline.index_path("files", root)
    assert stats.failed_files[0]["code"] == "folder_too_large"
    assert "MAX_SCAN_ENTRIES" in stats.failed_files[0]["hint"]


def test_excluded_directories_are_pruned_and_not_counted(app, tmp_path):
    root = _folder(tmp_path)
    (root / "keep.txt").write_text("keep this", encoding="utf-8")
    junk = root / "node_modules" / "pkg"
    junk.mkdir(parents=True)
    for n in range(20):
        (junk / f"m{n}.js").write_text(f"module {n}", encoding="utf-8")
    app.settings.indexing.max_scan_files = 3
    stats = app.pipeline.index_path("files", root)
    assert not stats.failed_files
    assert stats.files_indexed == 1
    assert stats.files_scanned == 1


def test_pruning_matches_per_file_exclusion(app):
    pipeline = app.pipeline
    from pathlib import Path

    base = Path("/base")
    patterns = ["**/node_modules/**", "docs/private/**", "*.log"]
    assert pipeline._dir_excluded(base / "node_modules", base, patterns)
    assert pipeline._dir_excluded(base / "a" / "node_modules", base, patterns)
    assert pipeline._dir_excluded(base / "docs" / "private", base, patterns)
    assert not pipeline._dir_excluded(base / "docs" / "public", base, patterns)
    assert not pipeline._dir_excluded(base / "src", base, patterns)


def test_filesystem_root_is_refused(app, tmp_path):
    root = tmp_path.anchor and __import__("pathlib").Path(tmp_path.anchor)
    stats = app.pipeline.index_path("files", root)
    assert stats.failed_files[0]["code"] == "path_too_broad"
    assert stats.files_indexed == 0


def test_symlinked_directory_is_not_followed(app, tmp_path):
    root = _folder(tmp_path)
    outside = _folder(tmp_path, "outside")
    (outside / "secret.txt").write_text("outside the folder", encoding="utf-8")
    (root / "inside.txt").write_text("inside the folder", encoding="utf-8")
    try:
        (root / "link").symlink_to(outside, target_is_directory=True)
    except (OSError, NotImplementedError):
        pytest.skip("symlinks not permitted on this platform")
    stats = app.pipeline.index_path("files", root)
    assert stats.files_indexed == 1
    assert str(outside / "secret.txt") not in app.store.source_counts("files")


def test_oversized_folder_does_not_wipe_existing_index(app, tmp_path):
    root = _folder(tmp_path)
    (root / "a.txt").write_text("first document", encoding="utf-8")
    assert app.pipeline.index_path("files", root).files_indexed == 1
    for n in range(5):
        (root / f"new{n}.txt").write_text(f"new doc {n}", encoding="utf-8")
    app.settings.indexing.max_scan_files = 3
    stats = app.pipeline.index_path("files", root)
    assert stats.failed_files[0]["code"] == "folder_too_large"
    assert stats.files_removed == 0
    assert str(root / "a.txt") in app.store.source_counts("files")


def test_sync_reports_partial_when_folder_outgrows_limit(app, tmp_path):
    root = _folder(tmp_path)
    (root / "a.txt").write_text("first document", encoding="utf-8")
    app.sync.index_and_register("files", root)
    for n in range(5):
        (root / f"new{n}.txt").write_text(f"new doc {n}", encoding="utf-8")
    app.settings.indexing.max_scan_files = 3
    result = app.sync.reconcile()["results"][0]
    assert result["status"] == "partial"
    assert "过大" in result["errors"][0]


# ------------------------------------------------------------------ uploads


@pytest.fixture
def client(app):
    tasks = TaskManager()
    with TestClient(create_web_app(app, app.settings, tasks), base_url="http://localhost") as c:
        yield c
    tasks.close()


def _upload(client, name, data, collection="files"):
    return client.post(
        "/api/upload", params={"collection": collection, "name": name, "index": "0"}, content=data
    )


def test_upload_rejects_known_binary_extension(client, app):
    resp = _upload(client, "setup.exe", b"MZ\x00\x00")
    assert resp.status_code == 415
    body = resp.json()
    assert body["code"] == "unsupported_type"
    assert ".exe" in body["error"]
    assert not (app.settings.corpus_dir / "files" / "setup.exe").exists()


def test_upload_rejects_binary_content_with_unknown_extension(client, app):
    resp = _upload(client, "data.xyz", b"\x00\x01\x02binary\x00")
    assert resp.status_code == 415
    assert resp.json()["code"] == "unsupported_type"
    folder = app.settings.corpus_dir / "files"
    assert not list(folder.glob("data.xyz*"))  # no leftover .part


def test_upload_accepts_text_and_supported_formats(client):
    assert _upload(client, "a.md", b"# hello").status_code == 200
    assert _upload(client, "notes.weird", b"readable text").status_code == 200


def test_upload_rejects_oversized_by_content_length(client, app):
    app.settings.indexing.max_file_bytes = 10
    resp = _upload(client, "big.txt", b"a" * 50)
    assert resp.status_code == 413
    assert resp.json()["code"] == "file_too_large"


def test_upload_collection_quota(client, app):
    app.settings.indexing.max_upload_collection_bytes = 100
    assert _upload(client, "a.txt", b"a" * 80).status_code == 200
    resp = _upload(client, "b.txt", b"b" * 80)
    assert resp.status_code == 413
    assert resp.json()["code"] == "collection_quota_exceeded"


def test_upload_refused_when_disk_nearly_full(client, app):
    app.settings.indexing.min_free_disk_bytes = 10**18
    resp = _upload(client, "a.txt", b"hello")
    assert resp.status_code == 507
    assert resp.json()["code"] == "disk_full"


def test_capabilities_endpoint(client, app):
    data = client.get("/api/capabilities").json()
    assert ".pdf" in data["extensions"] and ".docx" in data["extensions"]
    assert ".exe" in data["blocked_extensions"]
    assert ".exe" not in data["extensions"]
    assert "node_modules" in data["ignored_dirs"]
    assert data["max_file_bytes"] == app.settings.indexing.max_file_bytes
