from __future__ import annotations

import re

_TOKEN_RE = re.compile(r"[A-Za-z0-9_]+|[\u4e00-\u9fff]")

# Emoji / symbol ranges dropped before embedding (documents and queries).
_EMOJI_RE = re.compile(
    "[\U0001F1E6-\U0001F1FF]"  # regional indicators (flags)
    "|[\U0001F300-\U0001FAFF]"  # emoji & symbols
    "|[\u2600-\u27BF]"  # misc symbols / dingbats
    "|[\uFE0E\uFE0F]"  # variation selectors
)
_WHITESPACE_RE = re.compile(r"\s+")


def normalize(text: str) -> str:
    """Lightweight normalization for *embedding input* (documents and queries).

    Drops emoji and collapses runs of whitespace so a document and a query that
    differ only in decoration/formatting land in the same vector neighbourhood.
    Only affects the string sent to the model, never the stored chunk text.
    """
    if not text:
        return ""
    return _WHITESPACE_RE.sub(" ", _EMOJI_RE.sub("", text)).strip()


def tokenize(text: str) -> list[str]:
    """Lightweight, dependency-free tokenizer for Latin words and CJK chars.

    Falls back to character n-grams for very short inputs so that short queries
    still produce signal.
    """
    lowered = text.lower()
    tokens = _TOKEN_RE.findall(lowered)
    if len(tokens) < 2:
        for size in (2, 3):
            tokens.extend(lowered[i : i + size] for i in range(len(lowered) - size + 1))
    return tokens
