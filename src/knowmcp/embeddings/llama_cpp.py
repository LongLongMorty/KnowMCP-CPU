from __future__ import annotations

import os
import threading
from collections.abc import Sequence

from ..logging import get_logger
from ..text import normalize
from .base import EmbeddingProvider

logger = get_logger(__name__)

# Qwen3-Embedding's own query instruction (from its
# config_sentence_transformers.json). Applied automatically when
# query_prompt_name="auto" and the GGUF looks like a Qwen3 embedding model.
_QWEN3_QUERY_PROMPT = (
    "Instruct: Given a web search query, retrieve relevant passages that answer the query\nQuery:"
)


class LlamaCppEmbeddingProvider(EmbeddingProvider):
    """Dense embeddings from a GGUF model via llama.cpp (``llama-cpp-python``).

    Useful for decoder-architecture embedding models (e.g. Qwen3-Embedding),
    where GGUF Q8/Q4 on CPU is both faster and more faithful than the
    ONNX/torch paths. The GGUF must carry its pooling type (Qwen3-Embedding
    sets last-token pooling), so no manual pooling is needed here.

    ``llama_cpp`` is imported lazily, so the rest of the service starts even
    when it is not installed (the provider only fails if actually selected).
    """

    def __init__(
        self,
        model_path: str,
        *,
        n_threads: int = 0,
        n_ctx: int = 2048,
        n_batch: int = 0,
        dimension: int | None = None,
        normalize_vectors: bool = True,
        normalize_text: bool = True,
        query_prompt: str = "",
        query_prompt_name: str = "auto",
    ) -> None:
        self._model_path = model_path
        self._n_threads = n_threads
        self._n_ctx = n_ctx
        # Compute batch must be >= the longest sequence, otherwise llama.cpp
        # splits long sequences across micro-batches and last-token pooling
        # returns a wrong vector (measured: cos 0.34 for a 720-token chunk with
        # the default 512). Default it to n_ctx.
        self._n_batch = n_batch or n_ctx or 2048
        self._dimension = dimension or 1024
        self._normalize = normalize_vectors
        self._normalize_text = normalize_text
        self._query_prompt = query_prompt or ""
        self._query_prompt_name = query_prompt_name
        self._llm = None
        self._lock = threading.Lock()

    # ------------------------------------------------------------------ load

    def _load(self):
        if self._llm is not None:
            return self._llm
        with self._lock:
            if self._llm is None:
                if not self._model_path or not os.path.exists(self._model_path):
                    raise RuntimeError(
                        f"GGUF model not found: '{self._model_path}'. Set "
                        "KNOWMCP_EMBEDDING__MODEL_PATH to a .gguf file."
                    )
                try:
                    from llama_cpp import Llama
                except ImportError as exc:  # pragma: no cover
                    raise RuntimeError(
                        "provider 'llama-cpp' requires llama-cpp-python "
                        "(pip install llama-cpp-python). It has no wheel for "
                        "CPython 3.14 yet; use Python 3.11-3.12 for this provider."
                    ) from exc
                kwargs: dict = {"model_path": self._model_path, "embedding": True, "verbose": False}
                if self._n_threads > 0:
                    kwargs["n_threads"] = self._n_threads
                if self._n_ctx > 0:
                    kwargs["n_ctx"] = self._n_ctx
                if self._n_batch > 0:
                    kwargs["n_batch"] = self._n_batch
                    kwargs["n_ubatch"] = self._n_batch
                try:
                    self._llm = Llama(**kwargs)
                except TypeError:
                    # Older llama-cpp-python has no n_ubatch.
                    kwargs.pop("n_ubatch", None)
                    self._llm = Llama(**kwargs)
                try:
                    self._dimension = int(self._llm.n_embd())
                except Exception:  # noqa: BLE001
                    logger.debug("llama.cpp n_embd() unavailable; using configured dim", exc_info=True)
                logger.info(
                    "llama.cpp loaded %s (dim=%d, n_threads=%s)",
                    os.path.basename(self._model_path), self._dimension, self._n_threads or "auto",
                )
        return self._llm

    # ------------------------------------------------------------------ embed

    def _prep(self, texts: Sequence[str]) -> list[str]:
        if not self._normalize_text:
            return list(texts)
        return [normalize(text) for text in texts]

    def _embed(self, texts: Sequence[str]) -> list[list[float]]:
        llm = self._load()
        data = llm.create_embedding(list(texts))["data"]
        data = sorted(data, key=lambda item: item["index"])
        import numpy as np

        array = np.asarray([item["embedding"] for item in data], dtype="float32")
        if self._normalize:
            norms = np.linalg.norm(array, axis=1, keepdims=True)
            norms[norms == 0] = 1.0
            array = array / norms
        return [vector.tolist() for vector in array]

    def embed_documents(self, texts: Sequence[str]) -> list[list[float]]:
        if not texts:
            return []
        return self._embed(self._prep(texts))

    def embed_query(self, text: str) -> list[float]:
        prepared = self._prep([text])[0]
        prefix = self._query_prefix()
        query = f"{prefix}{prepared}" if prefix else prepared
        return self._embed([query])[0]

    def _query_prefix(self) -> str:
        if self._query_prompt:
            return self._query_prompt
        if self._query_prompt_name.strip().lower() == "auto" and "qwen3" in self.model_name.lower():
            return _QWEN3_QUERY_PROMPT
        return ""

    # ------------------------------------------------------------------ meta

    @property
    def model_name(self) -> str:
        return os.path.basename(self._model_path) or self._model_path

    @property
    def dimension(self) -> int:
        return self._dimension

    @property
    def supports_sparse(self) -> bool:
        return False

    def health(self) -> dict:
        status = super().health()
        status["backend"] = "llama.cpp"
        status["model_path"] = self._model_path
        status["loaded"] = self._llm is not None
        status["n_threads"] = self._n_threads or None
        if self._query_prompt:
            status["query_prompt"] = True
        return status

    def close(self) -> None:
        llm, self._llm = self._llm, None
        if llm is not None:
            try:
                del llm
            except Exception:  # noqa: BLE001
                logger.debug("llama.cpp close failed", exc_info=True)
