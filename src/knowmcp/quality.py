from __future__ import annotations

_REPLACEMENT = "\ufffd"

# Unicode ranges that rarely show up in normal Chinese/English documents, but
# appear in bulk when a PDF font lacks a ToUnicode CMap: glyph indices get
# mapped onto unrelated scripts (IPA, Indic, Tibetan, Arabic, ...). Used only
# to raise a warning, never to drop or alter data.
_SUSPICIOUS_RANGES: tuple[tuple[int, int], ...] = (
    (0x0180, 0x024F),  # Latin Extended-B
    (0x0250, 0x02AF),  # IPA Extensions
    (0x02B0, 0x02FF),  # Spacing Modifier Letters
    (0x0300, 0x036F),  # Combining Diacritical Marks
    (0x0370, 0x03FF),  # Greek and Coptic
    (0x0400, 0x04FF),  # Cyrillic
    (0x0530, 0x058F),  # Armenian
    (0x0590, 0x05FF),  # Hebrew
    (0x0600, 0x06FF),  # Arabic
    (0x0700, 0x074F),  # Syriac
    (0x0750, 0x077F),  # Arabic Supplement
    (0x07C0, 0x07FF),  # NKo
    (0x0800, 0x085F),  # Samaritan / Mandaic
    (0x08A0, 0x08FF),  # Arabic Extended-A
    (0x0900, 0x0DFF),  # Indic scripts
    (0x0E00, 0x0EFF),  # Thai / Lao
    (0x0F00, 0x0FFF),  # Tibetan
    (0x1000, 0x109F),  # Myanmar
    (0x10A0, 0x10FF),  # Georgian
    (0x1100, 0x11FF),  # Hangul Jamo
    (0x1D00, 0x1D7F),  # Phonetic Extensions
    (0x1E00, 0x1EFF),  # Latin Extended Additional
    (0xA000, 0xA4CF),  # Yi
    (0xE000, 0xF8FF),  # Private Use Area (garbled PDF fonts)
)

_MIN_CHARS = 40
_REPLACEMENT_THRESHOLD = 0.01
_SUSPICIOUS_THRESHOLD = 0.15


def _in_suspicious_range(code: int) -> bool:
    return any(low <= code <= high for low, high in _SUSPICIOUS_RANGES)


def assess_text(text: str) -> dict:
    """Heuristically score whether extracted text looks garbled.

    Returns a dict with ratios and a ``garbled`` boolean. Short strings are
    never flagged to avoid false positives on titles and code snippets.
    """
    total = len(text)
    if total == 0:
        return {
            "total": 0,
            "replacement_ratio": 0.0,
            "suspicious_ratio": 0.0,
            "garbled": False,
        }
    replacement = text.count(_REPLACEMENT)
    suspicious = sum(1 for ch in text if _in_suspicious_range(ord(ch)))
    replacement_ratio = replacement / total
    suspicious_ratio = suspicious / total
    garbled = total >= _MIN_CHARS and (
        replacement_ratio > _REPLACEMENT_THRESHOLD
        or suspicious_ratio > _SUSPICIOUS_THRESHOLD
    )
    return {
        "total": total,
        "replacement_ratio": round(replacement_ratio, 4),
        "suspicious_ratio": round(suspicious_ratio, 4),
        "garbled": garbled,
    }
