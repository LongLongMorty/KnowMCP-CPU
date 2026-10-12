from __future__ import annotations

from starlette.applications import Starlette
from starlette.responses import JSONResponse
from starlette.routing import Route
from starlette.testclient import TestClient

from knowmcp.config import ServerSettings, Settings
from knowmcp.server import _should_run_async, build_mcp_app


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
