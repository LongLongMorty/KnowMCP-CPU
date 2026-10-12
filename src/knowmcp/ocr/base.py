from __future__ import annotations

from abc import ABC, abstractmethod


class OcrEngine(ABC):
    """Local OCR backend. Implementations must run fully offline."""

    name: str = "ocr"

    @property
    def available(self) -> bool:
        return True

    @abstractmethod
    def image_to_text(self, image: bytes) -> str:
        """Return the text recognized in an encoded image (png/jpg/...)."""

    def health(self) -> dict:
        return {"provider": self.name, "available": self.available}
