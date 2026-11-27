"""Deterministic claim-level support checks.

This is deliberately not entailment.  A claim is ``supported`` when its content
terms and numbers appear in the cited evidence; paraphrases, negation,
directional opposites and unseen units are handled conservatively and may be
flagged instead of accepted.

The module is pure: the audit service supplies answer text and the text of the
cited chunks, and receives a JSON-ready summary.  Sentence selection and term
extraction reuse :mod:`knowmcp.quotes` so claims and quotes follow one lexical
model.
"""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from typing import Any

from .quotes import query_terms, select_quote

MAX_CLAIMS = 40
MAX_CLAIM_CHARS = 400
MIN_CLAIM_CHARS = 4
MAX_MISSING_TERMS = 8
MAX_EVIDENCE_PER_CLAIM = 3
MAX_CANDIDATES_PER_CLAIM = 5

COVERAGE_SUPPORTED = 0.8
COVERAGE_PARTIAL = 0.5
METHOD = "lexical_numeric_v2"

# Optional sign, thousands separators, decimal.  The lookbehind keeps "-12" in
# "2025-12-31" from being read as a negative number while still allowing " -12".
_NUMBER = re.compile(r"(?<![\d])[+-]?\d[\d,，]*(?:\.\d+)?")

_UNIT_SCALE: dict[str, tuple[str | None, Decimal]] = {
    "元": ("CNY", Decimal(1)),
    "人民币": ("CNY", Decimal(1)),
    "万元": ("CNY", Decimal(10_000)),
    "亿元": ("CNY", Decimal(100_000_000)),
    "千元": ("CNY", Decimal(1_000)),
    "百万元": ("CNY", Decimal(1_000_000)),
    "千万元": ("CNY", Decimal(10_000_000)),
    "美元": ("USD", Decimal(1)),
    "万美元": ("USD", Decimal(10_000)),
    "千美元": ("USD", Decimal(1_000)),
    "百万美元": ("USD", Decimal(1_000_000)),
    "港元": ("HKD", Decimal(1)),
    "万港元": ("HKD", Decimal(10_000)),
    "千港元": ("HKD", Decimal(1_000)),
    "百万港元": ("HKD", Decimal(1_000_000)),
    "欧元": ("EUR", Decimal(1)),
    "万欧元": ("EUR", Decimal(10_000)),
    "千欧元": ("EUR", Decimal(1_000)),
    "百万欧元": ("EUR", Decimal(1_000_000)),
    "%": ("%", Decimal(1)),
    "‰": ("‰", Decimal(1)),
    "万": (None, Decimal(10_000)),
    "亿": (None, Decimal(100_000_000)),
    "千": (None, Decimal(1_000)),
    "百": (None, Decimal(100)),
}

_UNIT_RE = re.compile(
    r"(?P<num>"
    + _NUMBER.pattern
    + r")\s*(?P<unit>"
    + "|".join(re.escape(unit) for unit in sorted(_UNIT_SCALE, key=len, reverse=True))
    + r")?"
)

_SENTENCE_MARKS = frozenset("。！？!?；;")
_BULLET = re.compile(r"^[ \t]*(?:[-*•]|\d{1,2}[.)、])[ \t]+")
_NEGATION_CN = ("不", "未", "无", "没有", "非")
_NEGATION_EN = re.compile(r"\b(?:not|no|never|none|neither|nor|without)\b|n't", re.IGNORECASE)
_DIRECTION_GROUPS = (
    ("增长", "下降"),
    ("增加", "减少"),
    ("上升", "下降"),
    ("提高", "降低"),
    ("盈利", "亏损"),
    ("流入", "流出"),
    ("高于", "低于"),
    ("扩大", "缩小"),
    ("increase", "decrease"),
    ("rise", "fall"),
    ("higher", "lower"),
    ("profit", "loss"),
    ("inflow", "outflow"),
    ("growth", "decline"),
)


@dataclass(frozen=True)
class Claim:
    """One sentence/line of an answer and the chunks it points at."""

    text: str
    start: int | None = None
    end: int | None = None
    citations: tuple[str, ...] = ()
    in_answer: bool = True


@dataclass(frozen=True)
class Evidence:
    """Text of a cited chunk, already validated by the audit service."""

    chunk_id: str
    text: str
    status: str = "ok"
    source_path: str | None = None
    table_id: str | None = None
    table_quality: dict[str, Any] | None = None


def _normalize(text: str) -> str:
    return unicodedata.normalize("NFKC", text or "")


def _decimal(raw: str) -> Decimal | None:
    cleaned = raw.replace(",", "").replace("，", "")
    try:
        return Decimal(cleaned)
    except InvalidOperation:
        return None


def extract_numbers(text: str) -> set[Decimal]:
    numbers: set[Decimal] = set()
    for match in _NUMBER.finditer(_normalize(text)):
        value = _decimal(match.group(0))
        if value is not None:
            numbers.add(value)
    return numbers


def extract_number_units(
    text: str,
) -> dict[Decimal, set[tuple[str | None, Decimal] | None]]:
    """Map each number to its possible units; ``None`` means no unit seen."""
    result: dict[Decimal, set[tuple[str | None, Decimal] | None]] = {}
    for match in _UNIT_RE.finditer(_normalize(text)):
        value = _decimal(match.group("num"))
        if value is None:
            continue
        unit = match.group("unit")
        result.setdefault(value, set()).add(_UNIT_SCALE.get(unit) if unit else None)
    return result


def _units_compatible(
    claim_unit: tuple[str | None, Decimal] | None,
    evidence_unit: tuple[str | None, Decimal] | None,
) -> bool:
    if claim_unit is None or evidence_unit is None:
        return True
    claim_family, claim_scale = claim_unit
    evidence_family, evidence_scale = evidence_unit
    if claim_scale != evidence_scale:
        return False
    return claim_family is None or evidence_family is None or claim_family == evidence_family


def has_negation(text: str) -> bool:
    return any(cue in text for cue in _NEGATION_CN) or bool(_NEGATION_EN.search(text))


def has_direction_conflict(claim: str, evidence: str) -> bool:
    """True when the claim and evidence use opposite directional cues.

    Only the selected evidence sentence is checked.  If it contains both
    directions the conflict is not reported, because the claim may refer to the
    matching half of a contrast such as "revenue grew but profit fell".
    """
    claim_low = claim.casefold()
    evidence_low = evidence.casefold()
    for positive, negative in _DIRECTION_GROUPS:
        claim_positive = positive in claim_low
        claim_negative = negative in claim_low
        evidence_positive = positive in evidence_low
        evidence_negative = negative in evidence_low
        if claim_positive and not claim_negative and evidence_negative and not evidence_positive:
            return True
        if claim_negative and not claim_positive and evidence_positive and not evidence_negative:
            return True
    return False


def claim_terms(text: str) -> list[str]:
    """Distinct lexical terms; pure numbers are handled by the numeric check."""
    terms = [term for term in query_terms(text) if not term.isdigit()]
    return list(dict.fromkeys(terms))


def _append_claim(
    claims: list[Claim], answer: str, start: int, end: int, max_claims: int
) -> bool:
    """Append one slice, merging sub-4-character fragments.  False when full."""
    while start < end and answer[start].isspace():
        start += 1
    while end > start and answer[end - 1].isspace():
        end -= 1
    if end <= start:
        return True
    text = answer[start:end]
    if len(text) < MIN_CLAIM_CHARS and not any(char.isdigit() for char in text):
        previous = claims[-1] if claims else None
        same_line = (
            previous is not None
            and previous.end is not None
            and "\n" not in answer[previous.end:start]
        )
        if same_line and len(previous.text) + 1 + len(text) <= MAX_CLAIM_CHARS:
            claims.pop()
            merged_start = previous.start if previous.start is not None else start
            merged_text = answer[merged_start:end].strip()
            claims.append(Claim(text=merged_text, start=merged_start, end=end))
        return True
    if len(claims) >= max_claims:
        return False
    claims.append(Claim(text=text, start=start, end=end))
    return True


def _split_long(segment: str, base: int) -> list[tuple[int, int]]:
    """Split a >MAX_CLAIM_CHARS segment on commas, then hard-cut."""
    if len(segment) <= MAX_CLAIM_CHARS:
        return [(base, base + len(segment))]
    pieces: list[tuple[int, int]] = []
    cursor = 0
    while cursor < len(segment):
        limit = min(cursor + MAX_CLAIM_CHARS, len(segment))
        cut = limit
        if limit < len(segment):
            comma = max(segment.rfind("，", cursor, limit), segment.rfind(",", cursor, limit))
            if comma > cursor:
                cut = comma + 1
        pieces.append((base + cursor, base + cut))
        cursor = cut
    return pieces


def split_claims(
    answer: str, max_claims: int = MAX_CLAIMS
) -> tuple[list[Claim], bool]:
    """Split an answer into sentence-like claims with source offsets.

    Returns ``(claims, truncated)``.  Bullets and numbering are stripped; short
    punctuation fragments are merged into the previous claim.  Pure-number
    fragments are kept because a numeric answer ("42") is a valid claim.
    """
    text = answer or ""
    claims: list[Claim] = []
    truncated = False
    offset = 0
    for line in text.splitlines(keepends=True):
        line_start = offset
        offset += len(line)
        content = line.rstrip("\r\n")
        if not content.strip():
            continue
        bullet = _BULLET.match(content)
        start = line_start + (bullet.end() if bullet else 0)
        content = text[start : line_start + len(content)]

        segment_start = 0
        for index, char in enumerate(content):
            end_of_sentence = char in _SENTENCE_MARKS
            if char == ".":
                next_char = content[index + 1] if index + 1 < len(content) else ""
                previous = content[index - 1] if index > 0 else ""
                year = content[max(0, index - 4) : index]
                is_year = len(year) == 4 and year.isdigit()
                if (
                    (not next_char or next_char.isspace())
                    and not (previous.isdigit() and next_char.isdigit())
                    and not is_year
                ):
                    end_of_sentence = True
            if not end_of_sentence:
                continue
            for piece_start, piece_end in _split_long(
                content[segment_start : index + 1], start + segment_start
            ):
                if not _append_claim(claims, text, piece_start, piece_end, max_claims):
                    truncated = True
                    return claims, truncated
            segment_start = index + 1
        if segment_start < len(content):
            for piece_start, piece_end in _split_long(
                content[segment_start:], start + segment_start
            ):
                if not _append_claim(claims, text, piece_start, piece_end, max_claims):
                    truncated = True
                    return claims, truncated
    return claims, truncated


def _coverage(terms: Sequence[str], texts: Sequence[str]) -> tuple[float, list[str]]:
    """IDF-weighted term coverage; missing rare terms hurt more."""
    if not terms:
        return 1.0, []
    lowered = [text.casefold() for text in texts]
    frequency = {
        term: sum(1 for text in lowered if term in text) for term in terms
    }
    weights = {
        term: (1.0 / frequency[term]) if frequency[term] else 1.0 for term in terms
    }
    total = sum(weights.values())
    matched = sum(weights[term] for term in terms if frequency[term])
    missing = [term for term in terms if not frequency[term]]
    return (matched / total if total else 0.0), missing


def _candidate_score(claim_text: str, evidence: Evidence) -> int:
    terms = claim_terms(claim_text)
    numbers = extract_numbers(claim_text)
    low = _normalize(evidence.text).casefold()
    return sum(1 for term in terms if term in low) + len(
        numbers & extract_numbers(evidence.text)
    )


def _pick_candidates(claim_text: str, evidence: Sequence[Evidence]) -> list[Evidence]:
    if len(evidence) <= MAX_CANDIDATES_PER_CLAIM:
        return list(evidence)
    # Never drop a chunk that carries a number from the claim: a missing
    # number is a hard ``unsupported`` signal, so ranking it out would create a
    # false negative when many chunks share the same words.
    numbers = extract_numbers(claim_text)
    with_numbers = [
        item for item in evidence if numbers & extract_numbers(item.text)
    ]
    picked = list(dict.fromkeys(with_numbers))[:MAX_CANDIDATES_PER_CLAIM]
    ranked = sorted(
        evidence,
        key=lambda item: _candidate_score(claim_text, item),
        reverse=True,
    )
    for item in ranked:
        if len(picked) >= MAX_CANDIDATES_PER_CLAIM:
            break
        if item not in picked:
            picked.append(item)
    return picked


def _unit_mismatches(
    claim_text: str, evidence: Sequence[Evidence]
) -> list[dict[str, Any]]:
    claim_units = extract_number_units(claim_text)
    if not claim_units:
        return []
    evidence_units: dict[Decimal, set[tuple[str | None, Decimal] | None]] = {}
    for item in evidence:
        for number, units in extract_number_units(item.text).items():
            evidence_units.setdefault(number, set()).update(units)
    mismatches: list[dict[str, Any]] = []
    for number, units in claim_units.items():
        seen = evidence_units.get(number)
        if not seen:
            continue
        if any(
            _units_compatible(claim_unit, evidence_unit)
            for claim_unit in units
            for evidence_unit in seen
        ):
            continue
        mismatches.append(
            {
                "number": str(number),
                "claim_units": sorted(
                    unit[0] + ":" + str(unit[1]) if unit else "none"
                    for unit in units
                ),
                "evidence_units": sorted(
                    unit[0] + ":" + str(unit[1]) if unit else "none"
                    for unit in seen
                ),
            }
        )
    return mismatches


def score_claim(claim_text: str, evidence: Sequence[Evidence]) -> dict[str, Any]:
    """Score one claim against its candidate evidence chunks."""
    terms = claim_terms(claim_text)
    claim_numbers = extract_numbers(claim_text)
    if not terms and not claim_numbers:
        return {
            "status": "unchecked",
            "coverage": 0.0,
            "numbers_ok": False,
            "missing_numbers": [],
            "unit_mismatches": [],
            "missing_terms": [],
            "negation_unverified": False,
            "direction_unverified": False,
            "reason": "no_terms",
            "evidence": [],
        }
    if not evidence:
        return {
            "status": "unchecked",
            "coverage": 0.0,
            "numbers_ok": False,
            "missing_numbers": sorted(str(number) for number in claim_numbers),
            "unit_mismatches": [],
            "missing_terms": terms[:MAX_MISSING_TERMS],
            "negation_unverified": False,
            "direction_unverified": False,
            "reason": "no_valid_citation",
            "evidence": [],
        }

    texts = [_normalize(item.text) for item in evidence]
    _, missing_terms = _coverage(terms, texts)
    evidence_numbers: set[Decimal] = set()
    for text in texts:
        evidence_numbers.update(extract_numbers(text))
    missing_numbers = sorted(str(number) for number in claim_numbers - evidence_numbers)
    mismatches = _unit_mismatches(claim_text, evidence)
    claim_units = extract_number_units(claim_text)

    entries: list[tuple[bool, float, dict[str, Any]]] = []
    for item in evidence:
        item_numbers = extract_numbers(item.text)
        item_units = extract_number_units(item.text)
        numbers_ok = claim_numbers <= item_numbers
        units_ok = True
        for number, units in claim_units.items():
            if number not in item_numbers:
                continue
            seen = item_units.get(number) or {None}
            if not any(
                _units_compatible(claim_unit, evidence_unit)
                for claim_unit in units
                for evidence_unit in seen
            ):
                units_ok = False
                break
        item_coverage, _ = _coverage(terms, [_normalize(item.text)])
        quote = select_quote(item.text, claim_text)
        entries.append(
            (
                numbers_ok and units_ok,
                item_coverage,
                {
                    "chunk_id": item.chunk_id,
                    "status": item.status,
                    "coverage": round(item_coverage, 3),
                    "quote": quote[0] if quote else None,
                    "quote_span": [quote[1], quote[2]] if quote else None,
                },
            )
        )
    compatible = [entry for entry in entries if entry[0]]
    best = max(compatible or entries, key=lambda entry: entry[1])
    coverage = best[1]
    entries.sort(key=lambda entry: (entry[0], entry[1]), reverse=True)
    best_quote = best[2].get("quote")
    negation_unverified = bool(
        best_quote and has_negation(claim_text) and not has_negation(best_quote)
    )
    direction_unverified = bool(
        best_quote and has_direction_conflict(claim_text, best_quote)
    )

    if missing_numbers or mismatches:
        status = "unsupported"
        reason = "missing_numbers" if missing_numbers else "unit_mismatch"
    elif coverage < COVERAGE_PARTIAL:
        status = "unsupported"
        reason = "low_coverage"
    elif coverage < COVERAGE_SUPPORTED or negation_unverified or direction_unverified:
        status = "partial"
        if direction_unverified:
            reason = "direction_unverified"
        elif negation_unverified:
            reason = "negation_unverified"
        else:
            reason = "partial_coverage"
    else:
        status = "supported"
        reason = None

    return {
        "status": status,
        "coverage": round(coverage, 3),
        "numbers_ok": not missing_numbers and not mismatches,
        "missing_numbers": missing_numbers,
        "unit_mismatches": mismatches,
        "missing_terms": missing_terms[:MAX_MISSING_TERMS],
        "negation_unverified": negation_unverified,
        "direction_unverified": direction_unverified,
        "reason": reason,
        "evidence": [entry[2] for entry in entries[:MAX_EVIDENCE_PER_CLAIM]],
    }


def summarize_claims(
    claims: Sequence[dict[str, Any]], truncated: bool
) -> dict[str, Any]:
    total = len(claims)
    counts = {
        status: sum(1 for claim in claims if claim["status"] == status)
        for status in ("supported", "partial", "unsupported", "unchecked")
    }
    if total == 0:
        status = "unchecked"
    elif counts["unsupported"]:
        status = "unsupported"
    elif counts["partial"] or counts["unchecked"]:
        status = "partial" if counts["supported"] or counts["partial"] else "unchecked"
    else:
        status = "supported"
    if truncated and status == "supported":
        status = "partial"

    warning = None
    if status == "unsupported":
        warning = (
            f"Claim-level support check: {counts['unsupported']}/{total} claims are "
            "not supported by the cited chunks. Citation existence does not prove "
            "the claim; revise the answer or state the evidence gap."
        )
    elif status == "partial":
        unresolved = counts["partial"] + counts["unsupported"] + counts["unchecked"]
        if unresolved:
            warning = (
                f"Claim-level support check: {unresolved}/{total} claims are only "
                "partially supported or unchecked. Verify them against the cited "
                "chunks before returning the answer."
            )
    elif status == "unchecked":
        warning = (
            "Claim-level support check could not evaluate the claims "
            "(no usable citations or too few content terms)."
        )
    if truncated:
        suffix = (
            f"Claim-level support check was truncated at {total} claims; later "
            "claims were not checked."
        )
        warning = f"{warning} {suffix}" if warning else suffix

    return {
        "method": METHOD,
        "status": status,
        "total": total,
        "supported": counts["supported"],
        "partial": counts["partial"],
        "unsupported": counts["unsupported"],
        "unchecked": counts["unchecked"],
        "truncated": truncated,
        "warning": warning,
    }


def assess_claims(
    claims: Sequence[Claim],
    evidence: Mapping[str, Evidence],
    default_citations: Iterable[str] = (),
    *,
    truncated: bool = False,
) -> dict[str, Any]:
    """Score every claim; returns ``{"claims": [...], "support": {...}}``."""
    usable = [
        chunk_id
        for chunk_id in dict.fromkeys(default_citations)
        if chunk_id in evidence and evidence[chunk_id].status in {"ok", "session_unavailable"}
    ]
    results: list[dict[str, Any]] = []
    for index, claim in enumerate(claims):
        if not claim.in_answer:
            result = {
                "status": "unchecked",
                "coverage": 0.0,
                "numbers_ok": False,
                "missing_numbers": sorted(str(number) for number in extract_numbers(claim.text)),
                "unit_mismatches": [],
                "missing_terms": [],
                "negation_unverified": False,
                "direction_unverified": False,
                "reason": "claim_not_in_answer",
                "evidence": [],
            }
        else:
            ids = list(dict.fromkeys(claim.citations or usable))
            candidates = [
                evidence[chunk_id]
                for chunk_id in ids
                if chunk_id in evidence
                and evidence[chunk_id].status in {"ok", "session_unavailable"}
            ]
            picked = _pick_candidates(claim.text, candidates)
            result = score_claim(claim.text, picked)
        result.update({"index": index, "text": claim.text})
        results.append(result)
    return {"claims": results, "support": summarize_claims(results, truncated)}
