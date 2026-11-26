"""Pick the span of a retrieved chunk that best supports the query.

The citation already says where a chunk came from; a quote says which sentence
inside it is the evidence.  Selection is lexical on purpose: it is cheap, runs
at query time, and works for every text format without re-indexing.

Hard-wrapped text (PDF pages) is joined into logical lines before selection, but
the returned quote is always an exact slice of the original ``text`` so that
``text[start:end] == quote``.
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

_SENTENCE_END = ("。", "！", "？", "!", "?", ".", ";", "；", ":")
_BLOCK_PREFIX = ("|", "#", ">", "-", "*", "```")
_NUMBERED = re.compile(r"^\s*\d+[.)、]")
_NUMBER = re.compile(r"\d[\d,，]*(?:\.\d+)?")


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


def _is_cjk(char: str) -> bool:
    return "\u4e00" <= char <= "\u9fff"


def _is_block_line(line: str) -> bool:
    stripped = line.strip()
    if not stripped:
        return True
    if stripped.startswith(_BLOCK_PREFIX) or line.startswith("    "):
        return True
    return bool(_NUMBERED.match(stripped))


def _starts_continuation(line: str) -> bool:
    stripped = line.lstrip()
    if not stripped:
        return False
    first = stripped[0]
    return _is_cjk(first) or first.islower() or first.isdigit()


def _looks_tabular_line(line: str) -> bool:
    """A layout row rather than prose: aligned columns or several numbers."""
    stripped = line.strip()
    if not stripped:
        return False
    return "  " in stripped or len(_NUMBER.findall(stripped)) >= 2


def _looks_tabular(text: str) -> bool:
    """Mostly aligned rows or short cells: joining would merge table rows."""
    lines = [line for line in text.splitlines() if line.strip()]
    if not lines:
        return False
    hits = sum(1 for line in lines if _looks_tabular_line(line))
    if hits / len(lines) >= 0.25:
        return True
    lengths = sorted(len(line.strip()) for line in lines)
    median = lengths[len(lengths) // 2]
    return len(lines) >= 3 and median <= 10


def _logical_text(text: str) -> tuple[str, list[int]]:
    """Join hard-wrapped continuation lines and map logical offsets to source.

    ``mapping[i]`` is the index in ``text`` of logical character ``i``.  A
    synthetic separator maps to the newline it replaced, so slicing the original
    text with the mapped range still covers the same characters.
    """
    if _looks_tabular(text):
        return text, list(range(len(text)))
    logical: list[str] = []
    mapping: list[int] = []
    index = 0
    size = len(text)
    while index < size:
        end = text.find("\n", index)
        if end < 0:
            end = size
        line = text[index:end]
        for position in range(index, end):
            logical.append(text[position])
            mapping.append(position)
        if end >= size:
            break
        next_start = end + 1
        next_end = text.find("\n", next_start)
        if next_end < 0:
            next_end = size
        next_line = text[next_start:next_end]
        joinable = (
            line.strip()
            and not _is_block_line(line)
            and not _looks_tabular_line(line)
            and not line.rstrip().endswith(_SENTENCE_END)
            and next_line.strip()
            and not _is_block_line(next_line)
            and not _looks_tabular_line(next_line)
            and _starts_continuation(next_line)
        )
        if joinable:
            left, right = line.rstrip()[-1], next_line.lstrip()[0]
            if not (_is_cjk(left) and _is_cjk(right)):
                logical.append(" ")
                mapping.append(end)
        else:
            logical.append("\n")
            mapping.append(end)
        index = next_start
    return "".join(logical), mapping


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

    ``quote`` is an exact slice of ``text`` (it may contain newlines from a
    hard-wrapped source).  ``start`` / ``end`` are offsets in ``text``.
    """
    if not text or not query:
        return None
    terms = query_terms(query)
    if not terms:
        return None
    tabular = _looks_tabular(text)
    logical, mapping = _logical_text(text)
    spans = list(_spans(logical))
    if tabular:
        # In a table-like block the answer is usually a data row, not the
        # header: prefer matching spans that also carry a number.
        numeric = [
            span
            for span in spans
            if _NUMBER.search(logical[span[0]:span[1]])
            and any(term in logical[span[0]:span[1]].lower() for term in terms)
        ]
        if numeric:
            spans = numeric
    if not spans:
        return None
    frequency: dict[str, int] = {}
    for start, end in spans:
        low = logical[start:end].lower()
        for term in terms:
            if term in low:
                frequency[term] = frequency.get(term, 0) + 1
    best: tuple[int, int] | None = None
    best_score = 0.0
    for start, end in spans:
        low = logical[start:end].lower()
        score = sum(
            len(term) / frequency[term]
            for term in terms
            if term in low and frequency.get(term)
        )
        if score and _SEPARATOR_AFTER.match(logical, end):
            score *= 0.5
        if score > best_score:
            best, best_score = (start, end), score
    if best is None:
        return None
    start, end = best
    if end - start > max_chars:
        low = logical[start:end].lower()
        positions = [low.find(term) for term in terms if low.find(term) >= 0]
        anchor = min(positions) if positions else 0
        start = max(start, start + anchor - max_chars // 3)
        end = min(end, start + max_chars)
    if end <= start:
        return None
    quote = text[mapping[start] : mapping[end - 1] + 1]
    return quote, mapping[start], mapping[end - 1] + 1
