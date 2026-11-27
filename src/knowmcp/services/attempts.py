"""Bounded, per-scope attempt counter for ``submit_answer`` retries.

The counter exists to stop an agent from resubmitting the same answer until it
runs out of turns.  It is deliberately in-memory and TTL-bounded: retries
happen within a session, and a restart should not carry a stale failure count
forward.  The audit record stores the attempt number for later inspection.
"""

from __future__ import annotations

import threading
import time
from collections import OrderedDict

MAX_ATTEMPTS = 3
TTL_SECONDS = 30 * 60
MAX_ENTRIES = 2000


class SubmitAttemptTracker:
    """Count submissions per (client scope, collection, question)."""

    def __init__(
        self,
        max_attempts: int = MAX_ATTEMPTS,
        ttl_seconds: float = TTL_SECONDS,
        max_entries: int = MAX_ENTRIES,
    ) -> None:
        self._max_attempts = max(1, int(max_attempts))
        self._ttl = max(0.0, float(ttl_seconds))
        self._max_entries = max(1, int(max_entries))
        self._entries: OrderedDict[tuple, tuple[int, float]] = OrderedDict()
        self._lock = threading.Lock()

    @property
    def max_attempts(self) -> int:
        return self._max_attempts

    def begin(
        self, session_key: object | None, collection: str, question: str
    ) -> int:
        """Return the 1-based attempt number for this submission."""
        key = self._key(session_key, collection, question)
        if key is None:
            return 1
        now = time.monotonic()
        with self._lock:
            self._evict(now)
            previous = self._entries.get(key)
            attempt = (previous[0] if previous else 0) + 1
            self._entries[key] = (attempt, now)
            self._entries.move_to_end(key)
            while len(self._entries) > self._max_entries:
                self._entries.popitem(last=False)
            return min(attempt, self._max_attempts)

    def reset(
        self, session_key: object | None, collection: str, question: str
    ) -> None:
        """Forget the counter after a successful submission."""
        key = self._key(session_key, collection, question)
        if key is None:
            return
        with self._lock:
            self._entries.pop(key, None)

    def _key(
        self, session_key: object | None, collection: str, question: str
    ) -> tuple | None:
        if session_key is None:
            return None
        try:
            hash(session_key)
            scope: object = session_key
        except TypeError:
            scope = id(session_key)
        question_key = " ".join((question or "").split()).casefold()
        return (scope, collection, question_key)

    def _evict(self, now: float) -> None:
        if self._ttl <= 0:
            return
        cutoff = now - self._ttl
        while self._entries:
            key, (_, seen) = next(iter(self._entries.items()))
            if seen >= cutoff:
                break
            self._entries.popitem(last=False)
