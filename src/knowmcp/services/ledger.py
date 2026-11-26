"""In-process evidence ledger: chunk ids returned within a session.

The ledger only answers "did this session retrieve this chunk?"  It is not a
correctness or entailment signal, and it is intentionally process-local.
"""

from __future__ import annotations

import threading
import time
from collections import OrderedDict
from collections.abc import Iterable

MAX_PER_SESSION = 500
TTL_SECONDS = 2 * 60 * 60


class EvidenceLedger:
    """Bounded, per-session set of retrieved chunk ids."""

    def __init__(
        self,
        max_per_session: int = MAX_PER_SESSION,
        ttl_seconds: float = TTL_SECONDS,
    ) -> None:
        self._max = max(1, int(max_per_session))
        self._ttl = max(0.0, float(ttl_seconds))
        self._lock = threading.Lock()
        # The session object itself is the key: the strong reference stops its
        # id() from being reused by a later connection while a bucket is alive.
        self._sessions: dict[object, OrderedDict[str, float]] = {}

    def _prune(self, now: float) -> None:
        if not self._ttl:
            return
        cutoff = now - self._ttl
        for key in list(self._sessions):
            bucket = self._sessions[key]
            while bucket and next(iter(bucket.values())) < cutoff:
                bucket.popitem(last=False)
            if not bucket:
                del self._sessions[key]

    def record(self, session_key: object | None, chunk_ids: Iterable[str]) -> None:
        if session_key is None:
            return
        now = time.time()
        with self._lock:
            self._prune(now)
            bucket = self._sessions.get(session_key)
            if bucket is None:
                bucket = self._sessions[session_key] = OrderedDict()
            for chunk_id in chunk_ids:
                if not chunk_id:
                    continue
                bucket[chunk_id] = now
                bucket.move_to_end(chunk_id)
            while len(bucket) > self._max:
                bucket.popitem(last=False)

    def contains(self, session_key: object | None, chunk_id: str) -> bool:
        if session_key is None or not chunk_id:
            return False
        now = time.time()
        with self._lock:
            bucket = self._sessions.get(session_key)
            if not bucket:
                return False
            timestamp = bucket.get(chunk_id)
            if timestamp is None:
                return False
            if self._ttl and timestamp < now - self._ttl:
                del bucket[chunk_id]
                return False
            return True

    def clear(self) -> None:
        with self._lock:
            self._sessions.clear()
