from __future__ import annotations

from starlette.applications import Starlette
from starlette.responses import JSONResponse
from starlette.routing import Route
from starlette.testclient import TestClient

from knowmcp.config import ServerSettings, Settings
from knowmcp.models import ContentType, SearchResult
from knowmcp.server import (
    _facts_payload,
    _result_payload,
    _should_run_async,
    _table_source_payload,
    build_mcp_app,
)
from knowmcp.table_quality import FACTS_REVIEW_WARNING, REVIEW_WARNING


def test_should_run_async_decisions() -> None:
    settings = Settings(_env_file=None)
    assert _should_run_async(settings, "short text") is False
    big = "x" * (settings.server.add_text_async_chars + 1)
    assert _should_run_async(settings, big) is True
    assert _should_run_async(settings) is True  # add_url always async
    sync = Settings(_env_file=None, server=ServerSettings(mcp_index_async=False))
    assert _should_run_async(sync, big) is False
    assert _should_run_async(sync) is False


def test_mcp_app_serves_sse_and_streamable_http() -> None:
    app = build_mcp_app()
    paths = {getattr(route, "path", None) for route in app.routes}
    assert "/sse" in paths
    assert "/mcp" in paths
    assert any(path and path.startswith("/messages") for path in paths)


def test_mcp_app_mounts_rest_api_on_same_port() -> None:
    async def ping(request):
        return JSONResponse({"pong": True})

    rest = Starlette(routes=[Route("/api/ping", ping)])
    app = build_mcp_app(rest)

    paths = {getattr(route, "path", None) for route in app.routes}
    assert "/mcp" in paths

    client = TestClient(app, base_url="http://localhost")
    response = client.get("/api/ping")
    assert response.status_code == 200
    assert response.json() == {"pong": True}


def test_host_guard_blocks_untrusted_host_and_origin() -> None:
    async def ping(request):
        return JSONResponse({"pong": True})

    rest = Starlette(routes=[Route("/api/ping", ping)])
    app = build_mcp_app(rest)

    # Default TestClient host "testserver" is not allow-listed.
    assert TestClient(app).get("/api/ping").status_code == 403

    ok = TestClient(app, base_url="http://localhost")
    assert ok.get("/api/ping").status_code == 200
    assert ok.get("/api/ping", headers={"host": "127.0.0.1"}).status_code == 200
    assert ok.get("/api/ping", headers={"origin": "http://evil.com"}).status_code == 403


def _image_result(text: str, grid: dict) -> SearchResult:
    return SearchResult(
        id="c1", text=text, score=1.0, collection="c", source_path="t.png",
        relative_path="t.png", content_type=ContentType.IMAGE, chunk_index=0,
        metadata={"kind": "image", "table_grid": grid},
    )


def test_result_payload_prepends_warning_for_review_tables() -> None:
    result = _image_result(
        "raw ocr text",
        {"n_rows": 5, "n_cols": 8, "confidence": 0.8,
         "needs_review": False, "row_density": 0.4},
    )
    payload = _result_payload(result)
    assert payload["text"] == f"{REVIEW_WARNING}\n\nraw ocr text"
    assert payload["citation"]["location"]["table_quality"]["status"] == "review"


def test_result_payload_keeps_ok_tables_untouched() -> None:
    # Image grids are always review now; an explicit stored ok (e.g. a
    # structured table or a manually cleared flag) must not grow a warning.
    result = SearchResult(
        id="c2", text="raw ocr text", score=1.0, collection="c", source_path="t.csv",
        relative_path="t.csv", content_type=ContentType.DOCUMENT, chunk_index=0,
        metadata={
            "kind": "table",
            "table_source": "csv",
            "table_quality": {"status": "ok", "reasons": [], "source": "csv"},
        },
    )
    payload = _result_payload(result)
    assert payload["text"] == "raw ocr text"
    assert payload["citation"]["location"]["table_quality"]["status"] == "ok"


def test_table_source_payload_exposes_raw_view() -> None:
    result = SearchResult(
        id="t1", text="| a | b |", score=1.0, collection="c", source_path="a.pdf",
        relative_path="a.pdf", content_type=ContentType.DOCUMENT, chunk_index=0,
        metadata={
            "kind": "table",
            "table_source": "pdf",
            "table_raw": "a 1\nb 2",
            "table_bbox": [1.0, 2.0, 3.0, 4.0],
            "page_size": [595.0, 842.0],
            "table_quality": {"status": "review", "reasons": []},
        },
    )
    payload = _table_source_payload(result)
    assert payload["parsed"] == "| a | b |"
    assert payload["raw"] == "a 1\nb 2"
    assert payload["table_bbox"] == [1.0, 2.0, 3.0, 4.0]
    assert payload["page_size"] == [595.0, 842.0]
    assert payload["table_quality"]["status"] == "review"


def test_table_source_payload_image_falls_back_to_ocr_text() -> None:
    result = SearchResult(
        id="t2", text="raw ocr", score=1.0, collection="c", source_path="a.png",
        relative_path="a.png", content_type=ContentType.IMAGE, chunk_index=0,
        metadata={"kind": "image", "table_bbox": [1.0, 2.0, 3.0, 4.0],
                  "image_size": [640, 480]},
    )
    payload = _table_source_payload(result)
    assert payload["raw"] == "raw ocr"
    assert payload["image_size"] == [640, 480]


def test_facts_payload_puts_warning_first_for_review() -> None:
    payload = _facts_payload([{"value": "3", "review_required": True}])
    assert list(payload)[0] == "warning"
    assert payload["warning"] == FACTS_REVIEW_WARNING
    assert payload["count"] == 1


def test_facts_payload_without_review_has_no_warning() -> None:
    payload = _facts_payload([{"value": "3", "review_required": False}])
    assert "warning" not in payload
    assert payload["count"] == 1
