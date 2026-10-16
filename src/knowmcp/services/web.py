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
        limit = max(0, self._settings.max_bytes)
        with httpx.Client(
            timeout=self._settings.timeout,
            follow_redirects=True,
            headers=headers,
        ) as client:
            with client.stream("GET", url) as response:
                response.raise_for_status()
                # Stream and stop at `max_bytes` **bytes**: a huge (or hostile)
                # response never has to be fully buffered or decoded first.
                body = bytearray()
                for chunk in response.iter_bytes():
                    if not chunk:
                        continue
                    remaining = limit - len(body)
                    if remaining <= 0:
                        break
                    body += chunk[:remaining]
                    if len(body) >= limit:
                        break
                final_url = str(response.url)
                encoding = response.encoding or "utf-8"
        content = bytes(body).decode(encoding, errors="replace")
        return FetchedPage(url=final_url, html=content)
