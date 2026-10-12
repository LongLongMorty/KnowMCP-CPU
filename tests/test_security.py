from __future__ import annotations

import pytest
from starlette.applications import Starlette
from starlette.middleware import Middleware
from starlette.responses import JSONResponse
from starlette.routing import Route
from starlette.testclient import TestClient

from knowmcp.http_guards import AuthGuard, host_of, validate_binding


def _guarded_app(token: str) -> Starlette:
    async def ping(request):
        return JSONResponse({"pong": True})

    return Starlette(
        routes=[Route("/api/ping", ping)],
        middleware=[Middleware(AuthGuard, token=token)],
    )


def test_auth_disabled_when_token_empty() -> None:
    client = TestClient(_guarded_app(""), base_url="http://localhost")
    assert client.get("/api/ping").status_code == 200


def test_auth_requires_bearer_token() -> None:
    client = TestClient(_guarded_app("s3cret"), base_url="http://localhost")
    assert client.get("/api/ping").status_code == 401
    assert client.get("/api/ping", headers={"authorization": "Bearer nope"}).status_code == 401
    ok = client.get("/api/ping", headers={"authorization": "Bearer s3cret"})
    assert ok.status_code == 200
    assert ok.json() == {"pong": True}


def test_validate_binding_loopback_ok_without_token() -> None:
    for host in ("127.0.0.1", "localhost", "::1", ""):
        validate_binding(host, "")


def test_validate_binding_lan_requires_token() -> None:
    with pytest.raises(SystemExit):
        validate_binding("0.0.0.0", "")
    validate_binding("0.0.0.0", "a-long-enough-token")
    with pytest.raises(SystemExit):
        validate_binding("192.168.1.10", "")


def test_host_of_parses_ipv6_and_ports() -> None:
    assert host_of("127.0.0.1:8001") == "127.0.0.1"
    assert host_of("[::1]:8001") == "::1"
    assert host_of("Example.COM") == "example.com"
