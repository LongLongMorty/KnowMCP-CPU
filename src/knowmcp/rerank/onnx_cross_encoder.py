"""Cross-encoder reranker on ONNX Runtime (CPU, e.g. INT8-quantized BGE reranker)."""

from __future__ import annotations

import threading
from collections.abc import Sequence
from pathlib import Path

from ..logging import get_logger
from ..models import SearchResult
from .base import Reranker

logger = get_logger(__name__)


class OnnxCrossEncoderReranker(Reranker):
    """Score (query, chunk) pairs with an exported cross-encoder ONNX model.

    Matches the eval-validated setup in docs/reppit/complex-pdf/
    reranker-optimization.md. The session and tokenizer load lazily, so a
    missing file or dependency surfaces on first use, not at startup.
    """

    def __init__(
        self,
        onnx_path: str,
        tokenizer_path: str = "",
        batch_size: int = 16,
        max_length: int = 512,
        num_threads: int = 0,
    ) -> None:
        if not onnx_path:
            raise ValueError("RERANK__ONNX_PATH is required for the onnx reranker")
        self._onnx_path = onnx_path
        # Default layout: <model_dir>/onnx/<file>.onnx with tokenizer in <model_dir>.
        self._tokenizer_path = tokenizer_path or str(Path(onnx_path).parent.parent)
        self._batch_size = max(1, batch_size)
        self._max_length = max_length
        self._num_threads = num_threads
        self._session = None
        self._tokenizer = None
        self._input_names: tuple[str, ...] = ()
        self._lock = threading.Lock()

    @property
    def name(self) -> str:
        return "onnx-cross-encoder"

    @property
    def model_name(self) -> str:
        return self._onnx_path

    def _load(self):
        with self._lock:
            if self._session is None:
                import onnxruntime as ort
                from transformers import AutoTokenizer

                options = ort.SessionOptions()
                if self._num_threads > 0:
                    options.intra_op_num_threads = self._num_threads
                session = ort.InferenceSession(
                    self._onnx_path, sess_options=options,
                    providers=["CPUExecutionProvider"],
                )
                self._tokenizer = AutoTokenizer.from_pretrained(
                    self._tokenizer_path, local_files_only=True
                )
                self._input_names = tuple(i.name for i in session.get_inputs())
                self._session = session
                logger.info("Loaded ONNX reranker %s", self._onnx_path)
        return self._session, self._tokenizer

    def rerank(
        self, query: str, results: Sequence[SearchResult], top_k: int
    ) -> list[SearchResult]:
        candidates = list(results)
        if not candidates:
            return []
        session, tokenizer = self._load()
        scores: list[float] = []
        for start in range(0, len(candidates), self._batch_size):
            batch = candidates[start : start + self._batch_size]
            encoded = tokenizer(
                [(query, item.text) for item in batch],
                padding=True, truncation=True,
                max_length=self._max_length, return_tensors="np",
            )
            # Feed only the inputs the graph declares (bge-reranker-base has
            # no token_type_ids).
            inputs = {n: encoded[n].astype("int64") for n in self._input_names if n in encoded}
            logits = session.run(None, inputs)[0].reshape(-1)
            scores.extend(float(x) for x in logits)
        for score, result in zip(scores, candidates, strict=True):
            result.rerank_score = score
        ranked = sorted(zip(scores, candidates, strict=True), key=lambda p: p[0], reverse=True)
        return [result for _, result in ranked[:top_k]]

    def health(self) -> dict:
        return {"provider": self.name, "model": self._onnx_path,
                "tokenizer": self._tokenizer_path, "loaded": self._session is not None}
