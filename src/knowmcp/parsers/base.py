from __future__ import annotations

from abc import ABC, abstractmethod
from collections.abc import Iterator
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from ..models import ContentType


@dataclass(slots=True)
class TextBlock:
    text: str
    metadata: dict[str, Any] = field(default_factory=dict)


class Parser(ABC):
    """Turns a file into a list of logical text blocks (before chunking)."""

    content_type: ContentType
    extensions: frozenset[str] = frozenset()

    def can_parse(self, path: Path) -> bool:
        return path.suffix.lower() in self.extensions

    @abstractmethod
    def parse(self, path: Path) -> list[TextBlock]: ...


def read_text(path: Path) -> str:
    data = path.read_bytes()
    for encoding in ("utf-8", "utf-8-sig", "gb18030", "latin-1"):
        try:
            return data.decode(encoding)
        except UnicodeDecodeError:
            continue
    return data.decode("utf-8", errors="replace")


_ENCODINGS = ("utf-8", "utf-8-sig", "gb18030", "latin-1")


def detect_encoding(path: Path, probe_size: int = 262_144) -> str:
    """Pick an encoding from a leading probe, mirroring ``read_text`` order.

    A truncated multi-byte sequence at the probe boundary is treated as valid
    (``unexpected end of data``), so a probe can split a character safely.
    """
    with path.open("rb") as handle:
        probe = handle.read(probe_size)
    for encoding in _ENCODINGS:
        try:
            probe.decode(encoding)
            return encoding
        except UnicodeDecodeError as exc:
            if exc.reason == "unexpected end of data":
                return encoding
    return "latin-1"


def iter_text_lines(path: Path) -> Iterator[str]:
    """Yield text lines lazily (bounded memory) with the same encoding fallback
    as :func:`read_text` — for large CSV/text files that should not be fully
    materialised."""
    encoding = detect_encoding(path)
    with path.open("r", encoding=encoding, errors="replace", newline="") as handle:
        for line in handle:
            yield line.rstrip("\r\n")
