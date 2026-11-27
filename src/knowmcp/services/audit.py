"""Answer-level attribution: validate citations and check claim support.

The server never sees the final answer; an agent must submit it explicitly.
Citation validation is deliberately shallow: the chunk must exist and a supplied
quote must appear in its text.  On top of that, claims are split from the answer
and checked against the cited text with a local, deterministic
``lexical_numeric_v2`` method.  It catches missing numbers, unit mismatches,
directional opposites and claims with no lexical overlap; it is not semantic
entailment.
"""

from __future__ import annotations

import time
import unicodedata
import uuid
from typing import Any

from ..claims import (
    MAX_CLAIMS,
    Claim,
    Evidence,
    assess_claims,
    split_claims,
    summarize_claims,
)
from ..indexing.state import IndexState
from ..logging import get_logger
from ..table_claims import TableCell, TableClaim, assess_table_claim
from ..vectorstore.base import VectorStore
from .facts import FactsService
from .ledger import EvidenceLedger

MAX_CITATIONS = 50
logger = get_logger(__name__)



def _normalize(text: str) -> str:
    return " ".join(unicodedata.normalize("NFKC", text).split()).casefold()


def _dedupe(items: list[dict]) -> list[dict]:
    seen: set[tuple[str, str | None]] = set()
    unique: list[dict] = []
    for item in items:
        key = (item["chunk_id"], item["quote"])
        if key in seen:
            continue
        seen.add(key)
        unique.append(item)
        if len(unique) >= MAX_CITATIONS:
            break
    return unique


class AnswerAuditService:
    """Validate and persist answer citations and claim-level support."""

    def __init__(
        self,
        state: IndexState,
        store: VectorStore,
        ledger: EvidenceLedger | None = None,
        facts: FactsService | None = None,
    ) -> None:
        self._state = state
        self._store = store
        self._ledger = ledger or EvidenceLedger()
        self._facts = facts

    def submit(
        self,
        collection: str,
        question: str,
        answer: str,
        citations: list[Any] | None,
        claims: list[dict] | None = None,
        *,
        session_key: object | None = None,
    ) -> dict:
        top_items = self._normalize_citations(citations)
        claim_objects, table_claims, claim_items, truncated = self._build_claims(
            answer, claims
        )
        all_items = _dedupe([*top_items, *claim_items])

        text_cache: dict[str, Any] = {}
        checked = [
            self._check(collection, item, session_key, text_cache)
            for item in all_items
        ]
        texts: dict[str, str] = {}
        for item in checked:
            text = item.pop("_text", None)
            if text is not None:
                texts.setdefault(item["chunk_id"], text)

        evidence: dict[str, Evidence] = {}
        by_chunk: dict[str, list[dict]] = {}
        for item in checked:
            by_chunk.setdefault(item["chunk_id"], []).append(item)
        for chunk_id, items in by_chunk.items():
            statuses = {item["status"] for item in items}
            if "ok" in statuses:
                chunk_status = "ok"
            elif "session_unavailable" in statuses:
                chunk_status = "session_unavailable"
            else:
                continue
            text = texts.get(chunk_id)
            if text is None:
                continue
            evidence[chunk_id] = Evidence(
                chunk_id=chunk_id,
                text=text,
                status=chunk_status,
                source_path=items[0].get("source_path"),
                table_id=items[0].get("table_id"),
                table_quality=items[0].get("table_quality"),
            )

        default_ids = [item["chunk_id"] for item in top_items]
        base = assess_claims(
            claim_objects,
            evidence,
            default_ids,
            truncated=truncated,
        )
        results = self._apply_table_checks(
            collection,
            base["claims"],
            claim_objects,
            table_claims,
            evidence,
            default_ids,
        )
        support = summarize_claims(results, truncated)
        support_data = {"claims": results, "support": support}
        support_status = support["status"]

        if not checked:
            citation_status = "invalid"
        elif all(
            item["status"] in {"ok", "session_unavailable"} for item in checked
        ):
            citation_status = "ok"
        elif any(item["status"] == "ok" for item in checked):
            citation_status = "partial"
        else:
            citation_status = "invalid"

        if citation_status == "invalid":
            status = "invalid"
        elif citation_status == "partial" or support_status in {
            "partial",
            "unsupported",
        }:
            status = "partial"
        else:
            status = "ok"

        warning = (
            support.get("warning")
            if support_status in {"partial", "unsupported"}
            else None
        )
        record = {
            "id": uuid.uuid4().hex,
            "collection": collection,
            "question": str(question or "").strip(),
            "answer": str(answer or "").strip(),
            "citations": checked,
            "support": support,
            "claims": support_data["claims"],
            "status": status,
            "warning": warning,
            "created_at": time.time(),
        }
        self._state.save_answer_audit(record)
        return record

    def _apply_table_checks(
        self,
        collection: str,
        results: list[dict],
        claims: list[Claim],
        table_claims: list[TableClaim | None],
        evidence: dict[str, Evidence],
        default_ids: list[str],
    ) -> list[dict]:
        for index, (result, claim, table_claim) in enumerate(
            zip(results, claims, table_claims, strict=False)
        ):
            if not claim.in_answer:
                continue
            cited_ids = list(dict.fromkeys(claim.citations or default_ids))
            cited_table_ids = sorted(
                {
                    evidence[chunk_id].table_id
                    for chunk_id in cited_ids
                    if chunk_id in evidence and evidence[chunk_id].table_id
                }
            )
            if table_claim is None:
                if cited_table_ids and result.get("status") in {
                    "supported",
                    "partial",
                }:
                    results[index] = {
                        **result,
                        "status": "partial",
                        "reason": "unverified_cell",
                        "table_check": {"table_ids": cited_table_ids},
                    }
                continue
            if not table_claim.row or not table_claim.col:
                results[index] = self._table_override(
                    result,
                    "partial",
                    "invalid_table_claim",
                    {
                        "table_id": table_claim.table_id,
                        "row": table_claim.row,
                        "col": table_claim.col,
                    },
                )
                continue
            table_id = table_claim.table_id
            if table_id is None:
                if len(cited_table_ids) == 1:
                    table_id = cited_table_ids[0]
                elif len(cited_table_ids) > 1:
                    results[index] = self._table_override(
                        result,
                        "partial",
                        "ambiguous_table",
                        {"table_ids": cited_table_ids},
                    )
                    continue
                else:
                    results[index] = self._table_override(
                        result,
                        "partial",
                        "table_context_missing",
                        {"row": table_claim.row, "col": table_claim.col},
                    )
                    continue
            if cited_table_ids and table_id not in cited_table_ids:
                results[index] = self._table_override(
                    result,
                    "partial",
                    "table_id_mismatch",
                    {"table_id": table_id, "cited_table_ids": cited_table_ids},
                )
                continue
            if self._facts is None:
                results[index] = self._table_override(
                    result,
                    "partial",
                    "table_facts_unavailable",
                    {"table_id": table_id},
                )
                continue
            try:
                facts = self._facts.lookup(
                    collection,
                    table_claim.row,
                    table_claim.col,
                    table_id=table_id,
                    include_abstain=True,
                    include_review=True,
                    limit=20,
                )
            except Exception:  # noqa: BLE001
                logger.warning("table fact lookup failed", exc_info=True)
                results[index] = self._table_override(
                    result,
                    "partial",
                    "table_facts_unavailable",
                    {"table_id": table_id},
                )
                continue
            cells = []
            for item in facts:
                citation = item.get("citation") or {}
                cells.append(
                    TableCell(
                        table_id=citation.get("table_id") or table_id,
                        row_label=str(citation.get("row_label") or ""),
                        col_label=str(citation.get("col_label") or ""),
                        value_text=str(item.get("value") or ""),
                        value_num=item.get("value_num"),
                        unit=item.get("unit"),
                        table_quality=item.get("table_quality"),
                        chunk_id=citation.get("chunk_id"),
                        source_path=citation.get("source_path"),
                        page=citation.get("page"),
                    )
                )
            table_result = assess_table_claim(
                claim.text,
                TableClaim(
                    table_id=table_id,
                    row=table_claim.row,
                    col=table_claim.col,
                    value=table_claim.value,
                ),
                cells,
            )
            results[index] = {
                **result,
                **table_result,
                "index": result.get("index", index),
                "text": result.get("text", claim.text),
            }
        return results

    @staticmethod
    def _table_override(
        result: dict, status: str, reason: str, table_check: dict
    ) -> dict:
        return {
            **result,
            "status": status,
            "reason": reason,
            "table_check": table_check,
        }

    def list(self, collection: str | None = None, limit: int = 20) -> dict:
        limit = max(1, min(int(limit), 100))
        rows = self._state.list_answer_audits(collection, limit)
        return {"count": len(rows), "audits": rows}

    def get(self, audit_id: str) -> dict | None:
        return self._state.get_answer_audit(audit_id)

    @staticmethod
    def _normalize_citations(citations: list[Any] | None) -> list[dict]:
        if isinstance(citations, (str, dict)):
            citations = [citations]
        if not isinstance(citations, (list, tuple)):
            return []
        items: list[dict] = []
        for citation in citations[:MAX_CITATIONS]:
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

    def _build_claims(
        self, answer: str, claims: list[dict] | None
    ) -> tuple[list[Claim], list[TableClaim | None], list[dict], bool]:
        if claims is None:
            parsed, truncated = split_claims(answer)
            return list(parsed), [None] * len(parsed), [], truncated
        if not isinstance(claims, (list, tuple)):
            return [], [], [], False

        normalized_answer = _normalize(answer)
        objects: list[Claim] = []
        table_claims: list[TableClaim | None] = []
        citation_items: list[dict] = []
        truncated = False
        for index, raw in enumerate(claims):
            if index >= MAX_CLAIMS:
                truncated = True
                break
            if not isinstance(raw, dict):
                continue
            text = str(raw.get("text") or raw.get("claim") or "").strip()
            if not text:
                continue
            items = self._normalize_citations(raw.get("citations"))
            citation_items.extend(items)
            objects.append(
                Claim(
                    text=text,
                    citations=tuple(item["chunk_id"] for item in items),
                    in_answer=_normalize(text) in normalized_answer,
                )
            )
            table = raw.get("table")
            if isinstance(table, dict):
                table_id = str(table.get("table_id") or "").strip() or None
                row = str(table.get("row") or "").strip()
                col = str(table.get("col") or "").strip()
                raw_value = table.get("value")
                value = str(raw_value).strip() if raw_value is not None else None
                table_claims.append(
                    TableClaim(
                        table_id=table_id,
                        row=row,
                        col=col,
                        value=value or None,
                    )
                )
            else:
                table_claims.append(None)
        if len(claims) > MAX_CLAIMS:
            truncated = True
        return objects, table_claims, citation_items, truncated

    def _check(
        self,
        collection: str,
        item: dict,
        session_key: object | None,
        text_cache: dict[str, Any],
    ) -> dict:
        chunk_id = item["chunk_id"]
        if chunk_id in text_cache:
            result = text_cache[chunk_id]
        else:
            results = self._store.read_context(collection, chunk_id, 0, 0)
            result = results[0] if results else None
            text_cache[chunk_id] = result

        if result is None:
            return {**item, "status": "chunk_not_found", "source_path": None}
        if item["quote"] and _normalize(item["quote"]) not in _normalize(
            result.text
        ):
            status = "quote_mismatch"
        elif session_key is None:
            status = "session_unavailable"
        elif not self._ledger.contains(session_key, chunk_id):
            status = "not_retrieved"
        else:
            status = "ok"
        metadata = result.metadata or {}
        return {
            **item,
            "status": status,
            "source_path": result.relative_path,
            "table_id": metadata.get("table_id"),
            "table_quality": metadata.get("table_quality"),
            "_text": result.text,
        }
