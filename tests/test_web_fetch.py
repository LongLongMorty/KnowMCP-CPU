from __future__ import annotations

from knowmcp.config import WebSettings
from knowmcp.services import web as web_module
from knowmcp.services.web import WebFetcher


class _FakeResponse:
    def __init__(self, chunks, *, url="https://example.com/", encoding="utf-8") -> None:
        self._chunks = chunks
        self.url = url
        self.encoding = encoding
        self.consumed = 0

    def raise_for_status(self) -> None:
        pass

    def iter_bytes(self):
        for chunk in self._chunks:
            self.consumed += 1
            yield chunk

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


class _FakeClient:
    def __init__(self, response) -> None:
        self._response = response

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def stream(self, method, url):
        return self._response


def _patch(monkeypatch, response) -> None:
    monkeypatch.setattr(web_module.httpx, "Client", lambda **kwargs: _FakeClient(response))


def test_fetch_stops_at_byte_limit(monkeypatch) -> None:
    response = _FakeResponse([b"a" * 10, b"b" * 10, b"c" * 10])
    _patch(monkeypatch, response)
    page = WebFetcher(WebSettings(max_bytes=15)).fetch("http://example.com")
    assert page.html == "a" * 10 + "b" * 5
    # The third chunk must never be pulled off the wire.
    assert response.consumed == 2


def test_fetch_decodes_utf8_without_truncating_text(monkeypatch) -> None:
    text = "你好，世界"
    response = _FakeResponse([text.encode("utf-8")])
    _patch(monkeypatch, response)
    page = WebFetcher(WebSettings(max_bytes=10_000)).fetch("example.com")
    assert page.html == text
    assert page.url == "https://example.com/"


def test_fetch_replaces_dangling_multibyte_byte(monkeypatch) -> None:
    response = _FakeResponse(["你好".encode()])  # 6 bytes
    _patch(monkeypatch, response)
    page = WebFetcher(WebSettings(max_bytes=4)).fetch("http://example.com")
    assert page.html.startswith("你")
    assert "\ufffd" in page.html
