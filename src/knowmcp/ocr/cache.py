from __future__ import annotations

import hashlib
import json
import sqlite3
import threading
import time
from collections import OrderedDict
from pathlib import Path

from ..db_schema import OCR_MIGRATIONS, migrate
from ..logging import get_logger
from .base import OcrEngine, OcrLine

logger = get_logger(__name__)


class CachingOcrEngine(OcrEngine):
    """Wraps an OCR engine with an LRU + on-disk cache keyed by image hash.

    OCR is one of the most expensive steps, so identical images (repeated logos,
    unchanged figures after a re-index) are only processed once.
    """

    def __init__(
        self,
        inner: OcrEngine,
        db_path: Path | None = None,
        maxsize: int = 1024,
    ) -> None:
        self._inner = inner
        self._maxsize = max(0, maxsize)
        self._mem: OrderedDict[str, str] = OrderedDict()
        self._lock = threading.Lock()
        self._conn: sqlite3.Connection | None = None
        if db_path is not None:
            try:
                db_path.parent.mkdir(parents=True, exist_ok=True)
                self._conn = sqlite3.connect(str(db_path), check_same_thread=False)
                migrate(self._conn, "OCR cache", OCR_MIGRATIONS)
            except Exception as exc:  # noqa: BLE001
                logger.warning("OCR cache disabled (%s)", exc)
                if self._conn is not None:
                    self._conn.close()
                self._conn = None

    @property
    def name(self) -> str:
        return self._inner.name

    @property
    def available(self) -> bool:
        return self._inner.available

    def image_to_text(self, image: bytes) -> str:
        key = hashlib.sha256(image).hexdigest()
        cached = self._get(key)
        if cached is not None:
            return cached
        text = self._inner.image_to_text(image)
        self._put(key, text)
        return text

    def image_to_lines(self, image: bytes) -> list[OcrLine]:
        # Separate namespace from the plain-text cache so legacy text entries
        # (and callers of image_to_text) never collide with structured ones.
        key = hashlib.sha256(image).hexdigest() + ":lines:v1"
        cached = self._get(key)
        if cached is not None:
            try:
                return [
                    OcrLine(
                        text=str(item["text"]),
                        box=tuple(float(v) for v in item.get("box", (0.0, 0.0, 0.0, 0.0))),
                        score=float(item.get("score", 1.0)),
                    )
                    for item in json.loads(cached)
                ]
            except (ValueError, TypeError, KeyError):
                pass
        lines = self._inner.image_to_lines(image)
        try:
            self._put(key, json.dumps([
                {"text": line.text, "box": list(line.box), "score": line.score}
                for line in lines
            ]))
        except (TypeError, ValueError):
            pass
        return lines

    def _get(self, key: str) -> str | None:
        with self._lock:
            if key in self._mem:
                self._mem.move_to_end(key)
                return self._mem[key]
            if self._conn is not None:
                try:
                    row = self._conn.execute(
                        "SELECT text FROM ocr_cache WHERE hash = ?", (key,)
                    ).fetchone()
                except Exception:  # noqa: BLE001
                    return None
                if row is not None:
                    self._remember(key, row[0])
                    return row[0]
        return None

    def _put(self, key: str, text: str) -> None:
        with self._lock:
            self._remember(key, text)
            if self._conn is not None:
                try:
                    self._conn.execute(
                        "INSERT OR REPLACE INTO ocr_cache (hash, text, created_at) "
                        "VALUES (?, ?, ?)",
                        (key, text, time.time()),
                    )
                    self._conn.commit()
                except Exception:  # noqa: BLE001
                    pass

    def _remember(self, key: str, text: str) -> None:
        if self._maxsize <= 0:
            return
        self._mem[key] = text
        while len(self._mem) > self._maxsize:
            self._mem.popitem(last=False)

    def close(self) -> None:
        with self._lock:
            if self._conn is not None:
                try:
                    self._conn.close()
                finally:
                    self._conn = None

    def health(self) -> dict:
        status = self._inner.health()
        status["cache"] = {
            "maxsize": self._maxsize,
            "memory_entries": len(self._mem),
            "persistent": self._conn is not None,
        }
        return status
