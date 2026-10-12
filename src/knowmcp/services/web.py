from __future__ import annotations

from dataclasses import dataclass

import httpx

from ..config import WebSettings


@dataclass(slots=True)
class FetchedPage:
    url: str
    html: str


class WebFetcher:
    def __init__(self, settings: WebSettings | None = None) -> None:
        self._settings = settings or WebSettings()

    def fetch(self, url: str) -> FetchedPage:
        if not url.startswith(("http://", "https://")):
            url = f"https://{url}"
        headers = {"User-Agent": self._settings.user_agent}
        with httpx.Client(
            timeout=self._settings.timeout,
            follow_redirects=True,
            headers=headers,
        ) as client:
            response = client.get(url)
            response.raise_for_status()
            content = response.text
        if len(content) > self._settings.max_bytes:
            content = content[: self._settings.max_bytes]
        return FetchedPage(url=str(response.url), html=content)
