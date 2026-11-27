"""Evidence ledger: chunk ids returned within a retrieval scope.

When a client identity is available the ledger is persisted in the manifest
SQLite database, so a restart or reconnect does not lose "this client retrieved
this chunk".  Requests without a client identity fall back to the original
process-local map.  The ledger is not a correctness or entailment signal.
"""

from __future__ import annotations

import threading
import time
from collections import OrderedDict
from collections.abc import Iterable

from ..indexing.state import IndexState
from ..logging import get_logger

logger = get_logger(__name__)

MAX_PER_SESSION = 500
TTL_SECONDS = 2 * 60 * 60


class EvidenceLedger:
    """Bounded, per-scope set of retrieved chunk ids."""

    def __init__(
        self,
        state: IndexState | None = None,
        max_per_session: int = MAX_PER_SESSION,
        ttl_seconds: float = TTL_SECONDS,
    ) -> None:
        self._state = state
        self._max = max(1, int(max_per_session))
        self._ttl = max(0.0, float(ttl_seconds))
        self._lock = threading.Lock()
        # The session object itself is the key for the process-local fallback:
        # the strong reference stops its id() from being reused while alive.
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

    def _persistent(self, session_key: object | None) -> bool:
        return isinstance(session_key, str) and self._state is not None

    def record(self, session_key: object | None, chunk_ids: Iterable[str]) -> None:
        if session_key is None:
            return
        now = time.time()
        if self._persistent(session_key):
            try:
                self._state.record_evidence(
                    str(session_key),
                    chunk_ids,
                    now,
                    max_per_scope=self._max,
                    ttl_seconds=self._ttl,
                )
                return
            except Exception:  # noqa: BLE001
                logger.warning("evidence ledger persist failed; using memory", exc_info=True)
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
        if self._persistent(session_key):
            cutoff = now - self._ttl if self._ttl else None
            try:
                return self._state.contains_evidence(
                    str(session_key), chunk_id, cutoff
                )
            except Exception:  # noqa: BLE001
                logger.warning("evidence ledger read failed; checking memory", exc_info=True)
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
        if self._state is not None:
            try:
                self._state.clear_evidence()
            except Exception:  # noqa: BLE001
                logger.warning("evidence ledger clear failed", exc_info=True)
