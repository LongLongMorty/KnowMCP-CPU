from __future__ import annotations

import time

import pytest
from starlette.testclient import TestClient

from knowmcp.config import Settings
from knowmcp.models import ContentType, HealthStatus, IndexStats, SearchResult
from knowmcp.parsers import ParserRegistry
from knowmcp.webui import _safe_collection, _safe_relative, create_web_app


def test_safe_relative_rejects_drive_and_traversal() -> None:
    assert _safe_relative("C:/Windows/evil.txt").as_posix() == "Windows/evil.txt"
    assert _safe_relative("../../evil.txt").as_posix() == "evil.txt"


def test_safe_collection_rules() -> None:
    assert _safe_collection("my notes") == "my notes"
    for bad in ("../x", "a/b", "a\\b", ""):
        with pytest.raises(ValueError):
            _safe_collection(bad)


class _FakePipeline:
    def __init__(self) -> None:
        self.collections = {"default": {"files": 0, "chunks": 0, "vectors": 0}}
        self.registry = ParserRegistry()

    def ensure_collection(self, name: str, recreate: bool = False) -> None:
        self.collections.setdefault(name, {"files": 0, "chunks": 0, "vectors": 0})

    def delete_collection(self, name: str) -> None:
        self.collections.pop(name, None)

    def collection_stats(self, name: str) -> dict:
        base = self.collections.get(name, {"files": 0, "chunks": 0, "vectors": 0})
        return {"collection": name, **base}

    def index_path(
        self, collection: str, path: str, force: bool = False, progress=None
    ) -> IndexStats:
        return IndexStats(
            collection=collection, files_scanned=1, files_indexed=1, chunks_written=2
        )


class _FakeSync:
    """Stands in for SyncService: forwards to the fake pipeline, records registrations."""

    def __init__(self, pipeline: _FakePipeline) -> None:
        self._pipeline = pipeline
        self.registered: list[tuple[str, str]] = []

    def index_and_register(self, collection, path, *, force=False, progress=None, keep_synced=None):
        stats = self._pipeline.index_path(collection, path, force=force, progress=progress)
        if keep_synced is not False:
            self.registered.append((collection, str(path)))
        return stats


class _FakeStore:
    def __init__(self, pipeline: _FakePipeline) -> None:
        self._pipeline = pipeline

    def list_collections(self) -> list[str]:
        return list(self._pipeline.collections)


class _FakeRetrieval:
    def search(self, collection: str, query: str, *, limit: int = 5, mode=None, **kwargs):
        return [
            SearchResult(
                id="1",
                score=0.9,
                text=f"hit for {query}",
                collection=collection,
                source_path="a.md",
                relative_path="a.md",
                content_type=ContentType.MARKDOWN,
                chunk_index=0,
                matched_by="dense",
            )
        ]


class _FakeApp:
    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        self.pipeline = _FakePipeline()
        self.store = _FakeStore(self.pipeline)
        self.retrieval = _FakeRetrieval()
        self.sync = _FakeSync(self.pipeline)

    def health(self) -> HealthStatus:
        return HealthStatus(status="ok", version="test")


@pytest.fixture()
def client(tmp_path) -> TestClient:
    # _env_file=None keeps tests hermetic (don't pick up the repo .env).
    settings = Settings(_env_file=None, data_dir=tmp_path)
    return TestClient(
        create_web_app(_FakeApp(settings), settings), base_url="http://localhost"
    )


def _wait(client: TestClient, task_id: str, timeout: float = 5.0) -> dict:
    deadline = time.time() + timeout
    while time.time() < deadline:
        task = client.get(f"/api/tasks/{task_id}").json()
        if task["status"] in {"done", "error"}:
            return task
        time.sleep(0.05)
    raise AssertionError("task did not finish")


def test_index_page(client: TestClient) -> None:
    response = client.get("/")
    assert response.status_code == 200
    assert "KnowMCP" in response.text


def test_api_responses_are_not_cached(client: TestClient) -> None:
    response = client.get("/api/collections")
    assert response.headers.get("cache-control") == "no-store"


def test_health_and_collections(client: TestClient) -> None:
    assert client.get("/api/health").json()["status"] == "ok"
    collections = client.get("/api/collections").json()
    assert collections[0]["collection"] == "default"


def test_create_and_delete_collection(client: TestClient) -> None:
    assert client.post("/api/collections", json={"name": "notes"}).status_code == 200
    names = [c["collection"] for c in client.get("/api/collections").json()]
    assert "notes" in names
    assert client.delete("/api/collections/notes").status_code == 200
    names = [c["collection"] for c in client.get("/api/collections").json()]
    assert "notes" not in names


def test_create_collection_rejects_bad_name(client: TestClient) -> None:
    response = client.post("/api/collections", json={"name": "../evil"})
    assert response.status_code == 400


def test_create_collection_rejects_invalid_json(client: TestClient) -> None:
    response = client.post(
        "/api/collections",
        content=b"{not json",
        headers={"content-type": "application/json"},
    )
    assert response.status_code == 400


def test_api_index_is_restricted_to_data_dir(client: TestClient) -> None:
    response = client.post("/api/index", json={"collection": "c", "path": "C:/Windows"})
    assert response.status_code == 403


def test_upload_indexes_and_stores_file(client: TestClient, tmp_path) -> None:
    response = client.post(
        "/api/upload?collection=docs&name=notes.txt&path=notes.txt",
        content=b"hello world",
        headers={"content-type": "application/octet-stream"},
    )
    assert response.status_code == 200
    task = _wait(client, response.json()["task_id"])
    assert task["status"] == "done"
    assert task["result"]["chunks_written"] == 2
    assert (tmp_path / "corpus" / "docs" / "notes.txt").read_bytes() == b"hello world"


def test_upload_can_skip_indexing(client: TestClient, tmp_path) -> None:
    response = client.post(
        "/api/upload?collection=docs&name=a.txt&path=a.txt&index=0",
        content=b"hello",
    )
    assert response.status_code == 200
    assert "task_id" not in response.json()
    assert (tmp_path / "corpus" / "docs" / "a.txt").read_bytes() == b"hello"


def test_upload_rejects_oversized_file(tmp_path) -> None:
    settings = Settings(_env_file=None, data_dir=tmp_path)
    settings.indexing.max_file_bytes = 100
    web = TestClient(create_web_app(_FakeApp(settings), settings), base_url="http://localhost")
    response = web.post(
        "/api/upload?collection=docs&name=big.txt",
        content=b"x" * 101,
    )
    assert response.status_code == 413


def test_reindex_submits_dir_level_task(client: TestClient, tmp_path) -> None:
    (tmp_path / "corpus" / "docs").mkdir(parents=True)
    response = client.post("/api/reindex", json={"collection": "docs"})
    assert response.status_code == 200
    task = _wait(client, response.json()["task_id"])
    assert task["status"] == "done"


def test_reindex_registers_upload_folder_for_sync(tmp_path) -> None:
    settings = Settings(_env_file=None, data_dir=tmp_path)
    fake = _FakeApp(settings)
    web = TestClient(create_web_app(fake, settings), base_url="http://localhost")
    (tmp_path / "corpus" / "docs").mkdir(parents=True)
    response = web.post("/api/reindex", json={"collection": "docs"})
    assert _wait(web, response.json()["task_id"])["status"] == "done"
    assert fake.sync.registered == [("docs", str((tmp_path / "corpus" / "docs").resolve()))]


def test_reindex_missing_collection_is_404(client: TestClient) -> None:
    assert client.post("/api/reindex", json={"collection": "nope"}).status_code == 404


def test_upload_path_traversal_is_contained(client: TestClient, tmp_path) -> None:
    response = client.post(
        "/api/upload?collection=docs&path=" + "..%2F..%2Fevil.txt",
        content=b"x",
    )
    assert response.status_code == 200
    assert not (tmp_path / "evil.txt").exists()
    assert (tmp_path / "corpus" / "docs" / "evil.txt").exists()


def test_search_returns_results(client: TestClient) -> None:
    data = client.get("/api/search?collection=default&q=hello").json()
    assert data["count"] == 1
    assert data["results"][0]["matched_by"] == "dense"
