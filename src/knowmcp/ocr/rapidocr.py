from __future__ import annotations

import os
import threading

from ..logging import get_logger
from .base import OcrEngine, OcrLine

logger = get_logger(__name__)


def _bbox(points) -> tuple[float, float, float, float]:
    xs = [float(point[0]) for point in points]
    ys = [float(point[1]) for point in points]
    return (min(xs), min(ys), max(xs), max(ys))


class RapidOcrEngine(OcrEngine):
    """RapidOCR (onnxruntime + bundled PP-OCR models): CPU, offline.

    The model is loaded lazily on first use so the service starts fast and the
    dependency is only imported when OCR is actually needed.
    """

    name = "rapidocr"

    def __init__(self, lang: str = "ch", num_threads: int = 0, angle_cls: bool = False) -> None:
        self._lang = lang
        self._num_threads = num_threads
        self._angle_cls = angle_cls
        self._engine = None
        self._lock = threading.Lock()

    @property
    def available(self) -> bool:
        try:
            import rapidocr_onnxruntime  # noqa: F401
        except Exception:  # noqa: BLE001
            return False
        return True

    def _load(self):
        if self._engine is not None:
            return self._engine
        with self._lock:
            if self._engine is None:
                # ONNX Runtime reads OMP_NUM_THREADS for its default intra-op
                # thread count; set it before onnxruntime is imported.
                if self._num_threads > 0:
                    os.environ.setdefault("OMP_NUM_THREADS", str(self._num_threads))
                from rapidocr_onnxruntime import RapidOCR

                kwargs = {}
                if self._num_threads > 0:
                    # RapidOCR's config.yaml pins intra_op_num_threads=-1 (all
                    # cores) and ORT's own pool ignores OMP_NUM_THREADS, so the
                    # cap must be passed explicitly. Measured: one engine used
                    # ~21 cores regardless of OMP_NUM_THREADS; intra=2 used ~2.7.
                    kwargs = {
                        "intra_op_num_threads": self._num_threads,
                        "inter_op_num_threads": 1,
                    }
                self._engine = RapidOCR(use_angle_cls=self._angle_cls, **kwargs)
        return self._engine

    def image_to_lines(self, image: bytes) -> list[OcrLine]:
        engine = self._load()
        result, _ = engine(image)
        if not result:
            return []
        lines: list[OcrLine] = []
        for entry in result:
            if len(entry) < 2 or not entry[1]:
                continue
            box = _bbox(entry[0]) if entry[0] else (0.0, 0.0, 0.0, 0.0)
            score = float(entry[2]) if len(entry) > 2 and entry[2] is not None else 1.0
            lines.append(OcrLine(text=str(entry[1]), box=box, score=score))
        return lines

    def image_to_text(self, image: bytes) -> str:
        return "\n".join(line.text for line in self.image_to_lines(image))

    def health(self) -> dict:
        status = super().health()
        status["lang"] = self._lang
        status["angle_cls"] = self._angle_cls
        status["loaded"] = self._engine is not None
        return status
