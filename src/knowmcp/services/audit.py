"""Answer-level attribution: validate cited chunks and store an audit record.

The server never sees the final answer; an agent must submit it explicitly.
Validation is deliberately shallow: the chunk must exist and a supplied quote
must appear in its text.  That catches fabricated or misquoted evidence without
pretending to judge whether the evidence supports the conclusion.
"""

from __future__ import annotations

import time
import unicodedata
import uuid
from typing import Any

from ..indexing.state import IndexState
from ..vectorstore.base import VectorStore
from .ledger import EvidenceLedger

MAX_CITATIONS = 50


def _normalize(text: str) -> str:
    return " ".join(unicodedata.normalize("NFKC", text).split()).casefold()


class AnswerAuditService:
    """Validate and persist answer citations."""

    def __init__(
        self,
        state: IndexState,
        store: VectorStore,
        ledger: EvidenceLedger | None = None,
    ) -> None:
        self._state = state
        self._store = store
        self._ledger = ledger or EvidenceLedger()

    def submit(
        self,
        collection: str,
        question: str,
        answer: str,
        citations: list[Any] | None,
        *,
        session_key: object | None = None,
    ) -> dict:
        checked = [
            self._check(collection, item, session_key)
            for item in self._normalize_citations(citations)
        ]
        if not checked:
            status = "invalid"
        elif all(
            item["status"] in {"ok", "session_unavailable"} for item in checked
        ):
            status = "ok"
        elif any(item["status"] == "ok" for item in checked):
            status = "partial"
        else:
            status = "invalid"
        record = {
            "id": uuid.uuid4().hex,
            "collection": collection,
            "question": str(question or "").strip(),
            "answer": str(answer or "").strip(),
            "citations": checked,
            "status": status,
            "created_at": time.time(),
        }
        self._state.save_answer_audit(record)
        return record

    def list(self, collection: str | None = None, limit: int = 20) -> dict:
        limit = max(1, min(int(limit), 100))
        rows = self._state.list_answer_audits(collection, limit)
        return {"count": len(rows), "audits": rows}

    def get(self, audit_id: str) -> dict | None:
        return self._state.get_answer_audit(audit_id)

    @staticmethod
    def _normalize_citations(citations: list[Any] | None) -> list[dict]:
        items: list[dict] = []
        for citation in (citations or [])[:MAX_CITATIONS]:
            if isinstance(citation, str):
                chunk_id, quote = citation, None
            elif isinstance(citation, dict):
                chunk_id = citation.get("chunk_id") or citation.get("id")
                quote = citation.get("quote")
            else:
                continue
            chunk_id = str(chunk_id or "").strip()
            if not chunk_id:
                continue
            items.append(
                {"chunk_id": chunk_id, "quote": str(quote) if quote else None}
            )
        return items

    def _check(
        self, collection: str, item: dict, session_key: object | None
    ) -> dict:
        results = self._store.read_context(collection, item["chunk_id"], 0, 0)
        if not results:
            return {**item, "status": "chunk_not_found", "source_path": None}
        result = results[0]
        if item["quote"] and _normalize(item["quote"]) not in _normalize(
            result.text
        ):
            status = "quote_mismatch"
        elif session_key is None:
            status = "session_unavailable"
        elif not self._ledger.contains(session_key, item["chunk_id"]):
            status = "not_retrieved"
        else:
            status = "ok"
        return {**item, "status": status, "source_path": result.relative_path}
