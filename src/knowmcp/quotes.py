"""Pick the span of a retrieved chunk that best supports the query.

The citation already says where a chunk came from; a quote says which sentence
inside it is the evidence.  Selection is lexical on purpose: it is cheap, runs
at query time, and works for every text format without re-indexing.
"""

from __future__ import annotations

import re
import unicodedata

_TERM = re.compile(r"[0-9a-zA-Z_]+|[\u4e00-\u9fff]+")
# Sentence-ish spans: newlines and CJK/English terminal punctuation.
_SPAN = re.compile(r"[^\n。！？!?]+[。！？!?]?")
_TABLE_RULE = re.compile(r"^\s*\|?[\s:|-]+\|?\s*$")
# A Markdown header row is followed by a separator; prefer the data rows.
_SEPARATOR_AFTER = re.compile(r"\s*\n\s*\|?[\s:|-]+\|?\s*(?:\n|$)")


def query_terms(query: str) -> list[str]:
    """Distinct match terms; CJK runs become overlapping bigrams."""
    terms: list[str] = []
    for token in _TERM.findall(unicodedata.normalize("NFKC", query or "")):
        if token[0].isascii():
            if len(token) >= 2:
                terms.append(token.lower())
        elif len(token) == 1:
            terms.append(token)
        else:
            terms.extend(token[index : index + 2] for index in range(len(token) - 1))
    return list(dict.fromkeys(terms))


def _spans(text: str):
    for match in _SPAN.finditer(text):
        start, end = match.span()
        while start < end and text[start].isspace():
            start += 1
        while end > start and text[end - 1].isspace():
            end -= 1
        if end - start < 4:  # too short to stand as evidence
            continue
        span = text[start:end]
        if _TABLE_RULE.match(span):  # Markdown separator
            continue
        yield start, end


def select_quote(
    text: str, query: str, max_chars: int = 240
) -> tuple[str, int, int] | None:
    """Return ``(quote, start, end)`` for the best-matching span, or ``None``.

    Offsets are relative to ``text``.  A span is a sentence, a Markdown table
    row, or a line.  Scores count distinct query terms, weighted by length, so
    a longer distinctive term beats several short common ones.
    """
    if not text or not query:
        return None
    terms = query_terms(query)
    if not terms:
        return None
    best: tuple[int, int] | None = None
    best_score = 0.0
    for start, end in _spans(text):
        low = text[start:end].lower()
        score = float(sum(len(term) for term in terms if term in low))
        if score and _SEPARATOR_AFTER.match(text, end):
            score *= 0.5
        if score > best_score:
            best, best_score = (start, end), score
    if best is None:
        return None
    start, end = best
    if end - start > max_chars:
        low = text[start:end].lower()
        positions = [low.find(term) for term in terms if low.find(term) >= 0]
        anchor = min(positions) if positions else 0
        start = max(start, start + anchor - max_chars // 3)
        end = min(end, start + max_chars)
    return text[start:end], start, end
