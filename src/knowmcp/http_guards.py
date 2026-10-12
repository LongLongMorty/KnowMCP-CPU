from __future__ import annotations

import hmac
from collections.abc import Sequence
from urllib.parse import urlsplit

# Hosts that mean "loopback only" — no authentication required. Binding the
# server anywhere else exposes the (unauthenticated) API and requires a token.
LOOPBACK_HOSTS = frozenset({"127.0.0.1", "localhost", "::1", ""})


def validate_binding(host: str, token: str) -> None:
    """Refuse to expose the unauthenticated API beyond loopback.

    Raises ``SystemExit`` when the server would bind to a non-loopback host
    without a Bearer token (which is the only thing protecting the data).
    """
    if (host or "") not in LOOPBACK_HOSTS and not (token or "").strip():
        raise SystemExit(
            f"Refusing to start: host={host!r} exposes the API on the network, but "
            "the server token is empty. Set a token, or bind to 127.0.0.1."
        )


def host_of(value: str) -> str:
    """Extract the hostname from a Host header value (IPv6/port aware)."""
    value = (value or "").strip()
    if value.startswith("["):  # IPv6 literal, e.g. "[::1]:8001"
        end = value.find("]")
        return value[1:end].lower() if end > 0 else value.lower()
    return value.rsplit(":", 1)[0].strip().lower()


class HostGuard:
    """Reject requests whose Host/Origin is not allow-listed.

    Mitigates DNS-rebinding / CSRF against the local (no-auth) service. It is a
    pure-ASGI middleware, so it never buffers or breaks SSE/streaming responses.
    Non-browser MCP clients send ``Host: localhost|127.0.0.1`` and no ``Origin``;
    browsers send the page origin, so cross-site requests are blocked.
    """

    def __init__(self, app, allowed_hosts: Sequence[str] | None = None) -> None:
        self.app = app
        self.allowed = {h.strip().lower() for h in (allowed_hosts or []) if h.strip()}

    async def __call__(self, scope, receive, send) -> None:
        if scope.get("type") == "http" and self.allowed:
            headers = {
                key.decode("latin-1").lower(): value.decode("latin-1")
                for key, value in scope.get("headers", [])
            }
            host = host_of(headers.get("host", ""))
            origin = headers.get("origin")
            origin_host = urlsplit(origin).hostname if origin else None
            if host not in self.allowed or (
                origin_host is not None and origin_host.lower() not in self.allowed
            ):
                body = b'{"error":"forbidden: host not allowed"}'
                await send(
                    {
                        "type": "http.response.start",
                        "status": 403,
                        "headers": [
                            (b"content-type", b"application/json"),
                            (b"content-length", str(len(body)).encode()),
                        ],
                    }
                )
                await send({"type": "http.response.body", "body": body})
                return
        await self.app(scope, receive, send)


class AuthGuard:
    """Require ``Authorization: Bearer <token>`` when a token is configured.

    A no-op when the token is empty, so the default loopback-only setup is
    unchanged. Setting a token lets the service be exposed beyond localhost
    (which the host/server refuses to do without one) without leaking the
    contents to anyone on the network.
    """

    def __init__(self, app, token: str = "") -> None:
        self.app = app
        self.token = (token or "").strip()

    async def __call__(self, scope, receive, send) -> None:
        if scope.get("type") == "http" and self.token:
            headers = {
                key.decode("latin-1").lower(): value.decode("latin-1")
                for key, value in scope.get("headers", [])
            }
            provided = ""
            auth = headers.get("authorization", "")
            if auth.lower().startswith("bearer "):
                provided = auth[7:].strip()
            if not (provided and hmac.compare_digest(provided, self.token)):
                body = b'{"error":"unauthorized"}'
                await send(
                    {
                        "type": "http.response.start",
                        "status": 401,
                        "headers": [
                            (b"content-type", b"application/json"),
                            (b"content-length", str(len(body)).encode()),
                            (b"www-authenticate", b"Bearer"),
                        ],
                    }
                )
                await send({"type": "http.response.body", "body": body})
                return
        await self.app(scope, receive, send)
