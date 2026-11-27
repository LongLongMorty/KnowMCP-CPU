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
    extract_numbers,
    split_claims,
    summarize_claims,
)
from ..indexing.state import IndexState
from ..logging import get_logger
from ..quotes import select_quote
from ..table_claims import TableCell, TableClaim, assess_table_claim
from ..vectorstore.base import VectorStore
from .attempts import SubmitAttemptTracker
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


_HARD_REASONS = frozenset(
    {
        "missing_numbers",
        "unit_mismatch",
        "negation_unverified",
        "direction_unverified",
        "low_coverage",
        "cell_value_mismatch",
        "table_quality_abstain",
    }
)
_SOFT_REASONS = frozenset(
    {
        "partial_coverage",
        "cell_not_found",
        "ambiguous_cell",
        "ambiguous_table",
        "unverified_cell",
        "table_quality_review",
        "table_quality_unknown",
        "table_facts_unavailable",
        "invalid_table_claim",
        "table_context_missing",
        "table_id_mismatch",
    }
)


def _severity(status: str, reason: str | None) -> str:
    if reason in _SOFT_REASONS:
        return "soft"
    if reason in _HARD_REASONS or status in {"unsupported", "invalid"}:
        return "hard"
    return "soft"


def _numbers(values) -> list[str]:
    return sorted({str(value) for value in values})[:8]


def _evidence_numbers(texts: dict[str, str], result: dict) -> list[str]:
    for entry in result.get("evidence") or []:
        text = texts.get(str(entry.get("chunk_id") or ""))
        if text:
            return _numbers(extract_numbers(text))
    return []


def _quote_from_evidence(
    texts: dict[str, str], result: dict, claim_text: str
) -> str | None:
    for entry in result.get("evidence") or []:
        text = texts.get(str(entry.get("chunk_id") or ""))
        if not text:
            continue
        picked = select_quote(text, claim_text)
        if picked is not None:
            return picked[0]
    return None


def _claim_feedback(
    index: int,
    claim: Claim,
    result: dict,
    texts: dict[str, str],
) -> dict | None:
    status = str(result.get("status") or "unchecked")
    if status == "supported":
        return None
    reason = result.get("reason")
    table = result.get("table_check") or {}
    missing = _numbers(result.get("missing_numbers") or [])
    units = result.get("unit_mismatches") or []
    prefix = f"Claim #{index + 1}"
    suggested_quote = None

    if reason == "missing_numbers":
        message = (
            f"{prefix}: number(s) {missing} were not found in the cited evidence."
        )
        evidence_numbers = _evidence_numbers(texts, result)
        if evidence_numbers:
            message += f" Evidence numbers: {evidence_numbers}."
        action = (
            "Use the exact source number/unit, or remove the number and state the "
            "evidence gap."
        )
    elif reason == "unit_mismatch":
        message = f"{prefix}: unit mismatch for {missing or 'the claim number'}."
        if units:
            message += f" Details: {units[:3]}."
        action = (
            "Use the source unit, or normalize consistently "
            "(e.g., 1500万元 = 0.15亿元)."
        )
    elif reason == "negation_unverified":
        message = (
            f"{prefix}: the claim contains negation but the cited evidence does not."
        )
        action = (
            "Either remove the negation or cite a source sentence that contains it."
        )
    elif reason == "direction_unverified":
        message = (
            f"{prefix}: the claim and the cited evidence use opposite directional cues."
        )
        action = (
            "Check whether the direction is up/down or in/out, and quote the "
            "sentence that states it."
        )
    elif reason in {"low_coverage", "partial_coverage"}:
        coverage = result.get("coverage")
        if isinstance(coverage, (int, float)):
            message = (
                f"{prefix}: only {coverage:.0%} of the claim terms appear in the "
                "cited evidence."
            )
        else:
            message = f"{prefix}: lexical overlap with the cited evidence is low."
        action = "Quote the supporting sentence or drop the unsupported wording."
        suggested_quote = _quote_from_evidence(texts, result, claim.text)
        if suggested_quote:
            message += f" Closest source span: {suggested_quote[:160]!r}."
    elif reason == "cell_value_mismatch":
        message = (
            f"{prefix}: table cell value is {table.get('value')!r}, which does not "
            "match the claim."
        )
        action = (
            "Fix the value, row, or column; use lookup_facts/read_table_source to "
            "confirm the cell."
        )
    elif reason == "ambiguous_cell":
        candidates = table.get("candidate_values") or []
        message = (
            f"{prefix}: row/column matched multiple cells: {candidates}."
        )
        action = "Add a sub-column label or table_id so the intended cell is unique."
    elif reason == "cell_not_found":
        message = (
            f"{prefix}: no table cell matched row={table.get('row')!r}, "
            f"col={table.get('col')!r}."
        )
        action = (
            "Check the row/column labels, or cite the table chunk and use "
            "read_table_source."
        )
    elif reason == "ambiguous_table":
        message = f"{prefix}: multiple table ids were cited; the table is ambiguous."
        action = "Pass the intended table_id explicitly."
    elif reason == "unverified_cell":
        message = f"{prefix}: a table chunk was cited without row/col coordinates."
        action = (
            "Add table: {row, col} (and table_id when several tables are cited)."
        )
    elif reason == "table_quality_review":
        message = f"{prefix}: the value matched, but the table is flagged for review."
        action = (
            "Verify the cell against raw OCR or the source page, or state the "
            "uncertainty."
        )
    elif reason == "table_quality_abstain":
        message = f"{prefix}: the table is flagged abstain and cannot support a value."
        action = (
            "Do not assert the value; state that the table is unusable or verify "
            "the source page."
        )
    elif reason == "table_quality_unknown":
        message = f"{prefix}: the table has no quality signal, so the value is unverified."
        action = "Verify the cell against the source; treat the value as uncertain."
    elif reason == "table_facts_unavailable":
        message = f"{prefix}: this table has no facts (image or unsupported layout)."
        action = (
            "Use text evidence or state the limitation; do not claim cell-level "
            "verification."
        )
    elif reason == "invalid_table_claim":
        message = f"{prefix}: table claim is missing row or column."
        action = (
            "Provide both row and col; table_id is optional when only one table is "
            "cited."
        )
    elif reason == "table_context_missing":
        message = (
            f"{prefix}: no table_id was supplied and no single table citation was "
            "found."
        )
        action = "Cite the table chunk or pass table_id."
    elif reason == "table_id_mismatch":
        message = f"{prefix}: table_id does not match any cited table chunk."
        action = "Use the table_id from the citation, or cite that table chunk."
    elif status == "unchecked":
        message = (
            f"{prefix}: could not be checked because no usable citation was provided."
        )
        action = "Cite a retrieved chunk that contains this claim."
    else:
        message = f"{prefix}: {status} ({reason or 'unverified'})."
        action = "Revise the claim or cite stronger evidence."

    citation_ids = list(
        dict.fromkeys(
            str(entry.get("chunk_id"))
            for entry in result.get("evidence") or []
            if entry.get("chunk_id")
        )
    )
    if not citation_ids:
        citation_ids = list(claim.citations or [])
    return {
        "scope": "claim",
        "claim_index": index + 1,
        "claim": claim.text,
        "status": status,
        "reason": reason,
        "severity": _severity(status, reason),
        "citation_ids": citation_ids,
        "message": message,
        "suggested_action": action,
        "suggested_quote": suggested_quote,
        "missing_numbers": missing,
        "unit_mismatches": units,
        "missing_terms": result.get("missing_terms") or [],
        "negation_unverified": bool(result.get("negation_unverified")),
        "direction_unverified": bool(result.get("direction_unverified")),
        "coverage": result.get("coverage"),
        "table_check": result.get("table_check"),
    }


def _citation_feedback(
    item: dict, texts: dict[str, str], question: str
) -> dict | None:
    status = str(item.get("status") or "")
    if status in {"ok", "session_unavailable"}:
        return None
    chunk_id = str(item.get("chunk_id") or "")
    text = texts.get(chunk_id) or ""
    suggested_quote = None
    if status == "quote_mismatch":
        picked = select_quote(text, item.get("quote") or question)
        if picked is not None:
            suggested_quote = picked[0]
        message = f"Citation {chunk_id}: the supplied quote was not found in the chunk."
        if suggested_quote:
            message += f" Closest source span: {suggested_quote[:160]!r}."
        action = "Use an exact source quote (see suggested_quote) or drop the quote."
        severity = "soft"
    elif status == "not_retrieved":
        message = (
            f"Citation {chunk_id}: this client did not retrieve the chunk in the "
            "current ledger window."
        )
        action = "Search or read the chunk in this client session before citing it."
        severity = "soft"
    elif status == "chunk_not_found":
        message = f"Citation {chunk_id}: the chunk does not exist in this collection."
        action = "Remove the citation or re-index the source."
        severity = "hard"
    else:
        message = f"Citation {chunk_id}: {status or 'unverified'}."
        action = "Re-check the citation before resubmitting."
        severity = "soft"
    return {
        "scope": "citation",
        "citation_id": chunk_id,
        "status": status,
        "severity": severity,
        "quote": item.get("quote"),
        "message": message,
        "suggested_action": action,
        "suggested_quote": suggested_quote,
    }


def _retry_policy(
    status: str, attempt: int, max_attempts: int, feedback: list[dict]
) -> dict:
    if status == "ok":
        return {
            "attempt": attempt,
            "max_attempts": max_attempts,
            "retryable": False,
            "do_not_retry": False,
            "next_action": None,
        }
    exhausted = attempt >= max_attempts
    hard = next(
        (item for item in feedback if item.get("severity") == "hard"), None
    )
    issue = hard or (feedback[0] if feedback else None)
    if issue:
        action = f"{issue.get('message')} {issue.get('suggested_action') or ''}".strip()
    else:
        action = (
            "Revise the answer or citations; repeating the same submission will "
            "not pass."
        )
    if exhausted:
        action = (
            "Stop retrying this answer. "
            f"{action} If the issue cannot be fixed, return the answer with an "
            "explicit evidence-gap note instead of an empty result."
        )
    return {
        "attempt": attempt,
        "max_attempts": max_attempts,
        "retryable": not exhausted,
        "do_not_retry": exhausted,
        "next_action": action[:1000],
    }


class AnswerAuditService:
    """Validate and persist answer citations and claim-level support."""

    def __init__(
        self,
        state: IndexState,
        store: VectorStore,
        ledger: EvidenceLedger | None = None,
        facts: FactsService | None = None,
        attempts: SubmitAttemptTracker | None = None,
    ) -> None:
        self._state = state
        self._store = store
        self._ledger = ledger or EvidenceLedger()
        self._facts = facts
        self._attempts = attempts or SubmitAttemptTracker()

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
        feedback: list[dict] = []
        for index, (claim, result) in enumerate(
            zip(claim_objects, results, strict=False)
        ):
            if not claim.in_answer:
                continue
            item = _claim_feedback(index, claim, result, texts)
            if item is not None:
                feedback.append(item)
        for item in checked:
            citation_item = _citation_feedback(item, texts, question)
            if citation_item is not None:
                feedback.append(citation_item)
        if status != "ok" and not feedback:
            feedback.append(
                {
                    "scope": "answer",
                    "status": status,
                    "severity": "hard" if status == "invalid" else "soft",
                    "message": (
                        "The submission could not be verified, but no claim or "
                        "citation detail was available."
                    ),
                    "suggested_action": (
                        "Cite at least one retrieved chunk and resubmit; if you "
                        "cannot, state the evidence gap."
                    ),
                }
            )
        attempt = self._attempts.begin(session_key, collection, question)
        retry = _retry_policy(
            status, attempt, self._attempts.max_attempts, feedback
        )
        if status == "ok":
            self._attempts.reset(session_key, collection, question)
        record = {
            "id": uuid.uuid4().hex,
            "collection": collection,
            "question": str(question or "").strip(),
            "answer": str(answer or "").strip(),
            "citations": checked,
            "support": support,
            "claims": support_data["claims"],
            "feedback": feedback,
            "retry": retry,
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
