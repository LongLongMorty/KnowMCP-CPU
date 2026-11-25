from __future__ import annotations

import json
import re
import shutil
import subprocess

import pytest
from starlette.testclient import TestClient

from knowmcp.indexing.state import IndexState
from knowmcp.tasks import TaskManager
from knowmcp.webui import INDEX_HTML, create_web_app


def test_collection_description_survives_restart_and_delete(app, corpus):
    app.pipeline.index_path("courses", corpus)
    app.pipeline.set_collection_description("courses", "课程讲义与检索实现")
    stats = app.pipeline.collection_stats("courses")
    assert stats["description"] == "课程讲义与检索实现"
    assert "markdown" in stats["content_types"]
    reopened = IndexState(app.settings.manifest_path)
    try:
        assert reopened.collection_info("courses")["description"] == stats["description"]
    finally:
        reopened.close()
    app.pipeline.delete_collection("courses")
    assert app.state.collection_info("courses")["description"] == ""


def test_empty_and_oversized_files_have_actionable_results(app, tmp_path):
    root = tmp_path / "docs"
    root.mkdir()
    (root / "empty.txt").write_text("")
    app.settings.indexing.max_file_bytes = 100
    (root / "large.txt").write_text("a" * 101)
    stats = app.pipeline.index_path("files", root)
    assert stats.files_indexed == 0
    assert stats.failed_files[0]["code"] == "no_text"
    assert "OCR" in stats.failed_files[0]["hint"]
    assert stats.skipped_files[0]["code"] == "file_too_large"
    assert stats.files_skipped == 1


def test_retry_only_failed_file_keeps_siblings(app, tmp_path, monkeypatch):
    root = tmp_path / "docs"
    root.mkdir()
    good = root / "good.txt"
    (root / "nested").mkdir()
    bad = root / "nested" / "bad.txt"
    good.write_text("Useful existing knowledge", encoding="utf-8")
    bad.write_text("A second distinct document", encoding="utf-8")
    original = app.pipeline._build_work

    def fail_one(collection, base, candidate):
        if candidate.file_path == bad:
            raise ValueError("broken parser")
        return original(collection, base, candidate)

    monkeypatch.setattr(app.pipeline, "_build_work", fail_one)
    first = app.pipeline.index_path("files", root)
    assert first.files_indexed == 1
    assert first.failed_files[0]["source_path"] == str(bad)
    monkeypatch.setattr(app.pipeline, "_build_work", original)
    retry = app.pipeline.retry_failed(first.model_dump())
    assert retry["files_scanned"] == 1
    assert retry["files_indexed"] == 1
    assert not retry["failed_files"]
    assert set(app.store.source_counts("files")) == {str(good), str(bad)}
    results = app.retrieval.search("files", "second document")
    assert next(r for r in results if r.source_path == str(bad)).relative_path == "nested/bad.txt"


def test_rest_description_context_and_mode(app):
    tasks = TaskManager()
    try:
        with TestClient(create_web_app(app, app.settings, tasks), base_url="http://localhost") as client:
            assert client.post("/api/collections", json={"name": "courses", "description": "课程讲义"}).status_code == 200
            assert client.patch("/api/collections/courses", json={"description": "408 课程"}).status_code == 200
            assert client.get("/api/collections/courses/stats").json()["description"] == "408 课程"
            app.pipeline.add_text("courses", "Computer operating systems and memory", source="notes.txt")
            result = client.get("/api/search", params={"collection": "courses", "q": "memory", "mode": "dense"}).json()
            assert result["effective_mode"] == "dense"
            chunk = result["results"][0]
            context = client.get("/api/context", params={"collection": "courses", "chunk_id": chunk["id"]}).json()
            # The quote is query-specific; context has no query.
            search_citation = dict(chunk["citation"])
            context_citation = dict(context["results"][0]["citation"])
            for payload in (search_citation, context_citation):
                payload.pop("quote", None)
                payload.pop("quote_span", None)
            assert context_citation == search_citation
            assert client.get("/api/context", params={"before": "99"}).status_code == 400
    finally:
        tasks.close()


def test_rest_retry_cannot_index_mcp_paths_outside_allowed_roots(app, tmp_path):
    tasks = TaskManager()
    task_id = tasks.submit(lambda: {"collection": "files", "failed_files": [
        {"source_path": str(tmp_path / "private.txt"), "retryable": True}
    ]})
    tasks.close()
    with TestClient(create_web_app(app, app.settings, tasks), base_url="http://localhost") as client:
        assert client.post(f"/api/tasks/{task_id}/retry").status_code == 403


def test_rest_retry_uses_persisted_failure_and_new_task(app, tmp_path):
    root = app.settings.corpus_dir / "files"
    root.mkdir(parents=True)
    (root / "good.txt").write_text("Existing knowledge")
    failed = root / "empty.txt"
    failed.write_text("")
    stats = app.pipeline.index_path("files", root)
    state = tmp_path / "task-history.json"
    first = TaskManager(state_path=state)
    task_id = first.submit(lambda: stats.model_dump(mode="json"))
    first.close()
    failed.write_text("Recovered evidence")
    restored = TaskManager(state_path=state)
    try:
        with TestClient(create_web_app(app, app.settings, restored), base_url="http://localhost") as client:
            response = client.post(f"/api/tasks/{task_id}/retry")
            assert response.status_code == 200
            new_id = response.json()["task_id"]
            assert new_id != task_id
            restored.close()
            task = client.get(f"/api/tasks/{new_id}").json()
            assert task["outcome"] == "success"
            assert task["user_summary"]["indexed"] == 1
            assert task["result"]["files_scanned"] == 1
            assert len(app.store.source_counts("files")) == 2
    finally:
        restored.close()


@pytest.mark.parametrize(("files", "outcome"), [(0, "failed"), (1, "partial_success")])
def test_import_summary_counts_and_outcome(files, outcome):
    manager = TaskManager()
    task_id = manager.submit(lambda: {"files_indexed": files, "errors": ["failed"],
                                      "failed_files": [{"retryable": True}]})
    manager.close()
    task = manager.get(task_id)
    assert task["outcome"] == outcome
    assert task["user_summary"]["failed"] == 1
    assert task["user_summary"]["retry_available"]


def test_console_javascript_syntax():
    node = shutil.which("node")
    if node is None:
        pytest.skip("Node is not installed")
    script = INDEX_HTML.split("<script>", 1)[1].split("</script>", 1)[0]
    checked = subprocess.run([node, "--check"], input=script, text=True,
                             encoding="utf-8", capture_output=True)
    assert checked.returncode == 0, checked.stderr


def test_mode_labels_do_not_change_request_values():
    node = shutil.which("node")
    if node is None:
        pytest.skip("Node is not installed")
    select = INDEX_HTML.split('<select id="qMode">', 1)[1].split("</select>", 1)[0]
    options = [{"explicit": re.search(r'value="([^"]+)"', attrs).group(1)
                if 'value="' in attrs else "", "textContent": label}
               for attrs, label in re.findall(r"<option([^>]*)>(.*?)</option>", select)]
    script = INDEX_HTML.split("<script>", 1)[1].split("let dragDepth", 1)[0]
    setup = """
const modeSelect = {value: 'sparse', options: OPTIONS.map(item => ({
  ...item, get value() { return this.explicit || this.textContent; }
}))};
const badge = {};
global.document = {getElementById: id => id === 'qMode' ? modeSelect : badge};
global.fetch = async () => ({ok: true, text: async () => JSON.stringify({
  status:'ok', retrieval_ready:true, embedding:{supports_sparse:false},
  vectorstore:{status:'ok', keyword_search:false}
})});
""".replace("OPTIONS", json.dumps(options))
    check = """
loadHealth().then(() => {
  const assert = require('node:assert/strict');
  assert.deepEqual(modeSelect.options.map(o => o.value), ['hybrid','dense','sparse']);
  assert.equal(modeSelect.options[2].disabled, true);
  assert.equal(modeSelect.value, 'dense');
}).catch(error => { console.error(error); process.exitCode = 1; });
"""
    result = subprocess.run([node], input=setup + script + check, text=True,
                            encoding="utf-8", capture_output=True)
    assert result.returncode == 0, result.stderr


@pytest.mark.asyncio
async def test_mcp_description_and_failed_retry_tools(app, monkeypatch):
    from knowmcp import server

    manager = TaskManager()
    monkeypatch.setattr(server, "get_app", lambda: app)
    monkeypatch.setattr(server, "get_task_manager", lambda: manager)
    try:
        await server.create_collection("courses", description="课程资料")
        await server.describe_collection("courses", "408 四门课程")
        listed = await server.list_collections()
        assert listed["collections"][0]["description"] == "408 四门课程"
        tools = {tool.name for tool in await server.mcp.list_tools()}
        assert {"describe_collection", "retry_failed"} <= tools
        with pytest.raises(ValueError):
            await server.retry_failed("missing")
        app.pipeline.add_text("courses", "Operating systems", source="notes")
        result = await server.search_across(["courses"], "operating", mode="dense")
        assert result["effective_mode"] == "dense"
    finally:
        manager.close()
