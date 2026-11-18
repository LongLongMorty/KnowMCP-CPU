from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass


@dataclass(slots=True)
class OcrLine:
    """One recognized text line with its box (points) and confidence."""

    text: str
    box: tuple[float, float, float, float] = (0.0, 0.0, 0.0, 0.0)
    score: float = 1.0

    @property
    def center_y(self) -> float:
        return (self.box[1] + self.box[3]) / 2

    @property
    def height(self) -> float:
        return max(0.0, self.box[3] - self.box[1])

    @property
    def left(self) -> float:
        return self.box[0]

    @property
    def has_geometry(self) -> bool:
        return self.box != (0.0, 0.0, 0.0, 0.0)


class OcrEngine(ABC):
    """Local OCR backend. Implementations must run fully offline."""

    name: str = "ocr"

    @property
    def available(self) -> bool:
        return True

    @abstractmethod
    def image_to_text(self, image: bytes) -> str:
        """Return the text recognized in an encoded image (png/jpg/...)."""

    def image_to_lines(self, image: bytes) -> list[OcrLine]:
        """Structured OCR result (text + box + confidence).

        The default wraps plain text, so engines that cannot report geometry
        still work; layout reconstruction simply falls back to one line each.
        """
        return [
            OcrLine(text=line)
            for line in self.image_to_text(image).splitlines()
            if line.strip()
        ]

    def health(self) -> dict:
        return {"provider": self.name, "available": self.available}
