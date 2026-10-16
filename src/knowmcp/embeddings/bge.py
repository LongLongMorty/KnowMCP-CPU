from __future__ import annotations

import os
import threading
from collections.abc import Sequence
from pathlib import Path

from ..logging import get_logger
from ..text import normalize
from .base import EmbeddingProvider, SparseVector

_BGE_M3_DIMENSION = 1024

# Prompt names tried, in order, when query_prompt_name="auto".
_AUTO_QUERY_PROMPTS = ("query", "web_search_query", "search_query", "retrieval_query")

logger = get_logger(__name__)


def resolve_query_prompt_name(prompts: dict | None, configured: str = "auto") -> str | None:
    """Pick which sentence-transformers prompt to apply to queries.

    ``configured`` is "auto" (first known query prompt the model defines),
    "none"/"" (no prompt) or an explicit prompt name.
    """
    prompts = prompts or {}
    value = (configured or "").strip()
    if value.lower() in {"", "none", "off"}:
        return None
    if value.lower() != "auto":
        if value not in prompts:
            raise ValueError(
                f"Query prompt '{value}' is not defined by the model. "
                f"Available: {', '.join(sorted(prompts)) or '(none)'}"
            )
        return value
    # sentence-transformers >= 5 injects empty "query"/"document" entries into
    # every model's prompts, so an empty value means "not defined".
    for name in _AUTO_QUERY_PROMPTS:
        if prompts.get(name):
            return name
    return None


class BgeM3EmbeddingProvider(EmbeddingProvider):
    """BGE-M3 provider for local CPU/GPU inference.

    Two backends are used:

    - **FlagEmbedding** (`BGEM3FlagModel`) when sparse vectors are enabled. M3
      produces dense + sparse + colbert in a single forward pass, so one model
      instance serves both, keeping the memory footprint at a single copy.
    - **sentence-transformers** for dense-only mode (lighter dependency).

    Heavy dependencies are imported lazily so the process can start, list
    collections and serve health checks before the model is loaded.
    """

    def __init__(
        self,
        model_name: str = "BAAI/bge-m3",
        device: str = "cpu",
        batch_size: int = 32,
        normalize: bool = True,
        sparse: bool = True,
        max_length: int = 8192,
        dimension: int | None = None,
        trust_remote_code: bool = False,
        local_files_only: bool = True,
        num_threads: int = 0,
        query_prompt_name: str = "auto",
        query_prompt: str = "",
        normalize_text: bool = True,
    ) -> None:
        self._model_name = model_name
        self._device = device
        self._batch_size = batch_size
        self._normalize = normalize
        self._want_sparse = sparse
        self._max_length = max_length
        self._dimension = dimension or _BGE_M3_DIMENSION
        self._trust_remote_code = trust_remote_code
        self._local_files_only = local_files_only
        self._num_threads = num_threads
        self._query_prompt_name = query_prompt_name
        self._query_prompt = query_prompt
        self._normalize_text = normalize_text
        # Resolved query prefix for the sentence-transformers backend (set on load).
        self._st_query_prefix = ""
        # Local-first: never reach the network when the model is cached, so an
        # offline machine does not stall on HuggingFace connection retries.
        if local_files_only:
            os.environ.setdefault("HF_HUB_OFFLINE", "1")
            os.environ.setdefault("TRANSFORMERS_OFFLINE", "1")
        self._st_model = None
        self._flag_model = None
        self._sparse_failed = not sparse
        self._lock = threading.Lock()

    def _apply_threads(self) -> None:
        if self._num_threads <= 0:
            return
        os.environ.setdefault("OMP_NUM_THREADS", str(self._num_threads))
        try:
            import torch

            torch.set_num_threads(self._num_threads)
        except Exception:  # noqa: BLE001
            logger.debug("Could not set torch threads", exc_info=True)

    def _prep(self, texts: Sequence[str]) -> list[str]:
        if not self._normalize_text:
            return list(texts)
        return [normalize(text) for text in texts]

    # ------------------------------------------------------------------ loading

    def _resolve_local_snapshot(self) -> str | None:
        """Return the cached snapshot directory for the model, if present.

        Passing a local directory to FlagEmbedding skips its internal
        ``snapshot_download`` check, which otherwise fails when optional files
        (e.g. the ONNX external-data blob) are not cached even though the
        PyTorch weights needed here are present.
        """
        if os.path.isdir(self._model_name):
            return self._model_name
        try:
            from huggingface_hub import constants
        except Exception:  # noqa: BLE001
            return None
        repo_dir = Path(constants.HF_HUB_CACHE) / (
            "models--" + self._model_name.replace("/", "--")
        )
        snapshots = repo_dir / "snapshots"
        if not snapshots.is_dir():
            return None
        ref = repo_dir / "refs" / "main"
        if ref.is_file():
            commit = ref.read_text(encoding="utf-8").strip()
            candidate = snapshots / commit
            if candidate.is_dir():
                return str(candidate)
        revisions = [d for d in snapshots.iterdir() if d.is_dir()]
        if not revisions:
            return None
        return str(max(revisions, key=lambda path: path.stat().st_mtime))

    def _load_st(self):
        if self._st_model is not None:
            return self._st_model
        with self._lock:
            if self._st_model is None:
                self._apply_threads()
                from sentence_transformers import SentenceTransformer

                try:
                    model = SentenceTransformer(
                        self._model_name,
                        device=self._device,
                        trust_remote_code=self._trust_remote_code,
                        local_files_only=self._local_files_only,
                    )
                except Exception as exc:  # noqa: BLE001
                    if self._local_files_only:
                        raise RuntimeError(
                            f"Embedding model '{self._model_name}' is not available in the "
                            "local cache and network access is disabled. Pre-download it, or "
                            "set KNOWMCP_EMBEDDING__LOCAL_FILES_ONLY=false to allow downloading."
                        ) from exc
                    raise
                # Never exceed the model's own limit: forcing 8192 onto a
                # 512-position model (e.g. bge-*-zh-v1.5) crashes on long chunks.
                native = getattr(model, "max_seq_length", None)
                model.max_seq_length = (
                    min(self._max_length, native) if native else self._max_length
                )
                if native and self._max_length > native:
                    logger.info(
                        "Model '%s' supports %d tokens; longer chunks are truncated.",
                        self._model_name,
                        native,
                    )
                try:
                    dim = model.get_embedding_dimension()
                except AttributeError:  # older sentence-transformers
                    dim = model.get_sentence_embedding_dimension()
                if dim:
                    self._dimension = int(dim)
                self._st_query_prefix = self._resolve_st_prefix(model)
                self._st_model = model
        return self._st_model

    def _resolve_st_prefix(self, model) -> str:
        """Query prefix for a loaded sentence-transformers model.

        Instruction-tuned models (e.g. harrier, e5, Qwen3-Embedding) expect
        queries to carry the prompt they were trained with; encoding bare
        queries against unprefixed documents noticeably hurts recall.
        """
        if self._query_prompt:
            return self._query_prompt
        prompts = getattr(model, "prompts", None) or {}
        name = resolve_query_prompt_name(prompts, self._query_prompt_name)
        if name is None:
            defined = sorted(k for k, v in prompts.items() if v)
            if defined and self._query_prompt_name.strip().lower() == "auto":
                logger.info(
                    "Model '%s' defines prompts %s but none looks like a query "
                    "prompt; set KNOWMCP_EMBEDDING__QUERY_PROMPT_NAME to pick one.",
                    self._model_name,
                    defined,
                )
            return ""
        logger.info("Query prompt for '%s': %s", self._model_name, name)
        return prompts[name]

    def _load_flag(self):
        """Load the FlagEmbedding backend (dense + sparse in one model)."""
        if self._flag_model is not None:
            return self._flag_model
        if self._sparse_failed:
            return None
        with self._lock:
            if self._flag_model is not None:
                return self._flag_model
            if self._sparse_failed:
                return None
            self._apply_threads()
            from FlagEmbedding import BGEM3FlagModel

            target = self._model_name
            if self._local_files_only:
                local = self._resolve_local_snapshot()
                if local is None:
                    logger.warning(
                        "Sparse embeddings disabled: no local snapshot for '%s'. "
                        "Pre-download the model or set "
                        "KNOWMCP_EMBEDDING__LOCAL_FILES_ONLY=false.",
                        self._model_name,
                    )
                    self._sparse_failed = True
                    return None
                target = local
            try:
                self._flag_model = BGEM3FlagModel(
                    target,
                    use_fp16=self._device.startswith("cuda"),
                    devices=self._device,
                )
            except Exception as exc:  # noqa: BLE001
                logger.warning(
                    "Sparse embeddings disabled: FlagEmbedding backend unavailable (%s). "
                    "Falling back to dense-only.",
                    exc,
                )
                self._sparse_failed = True
                return None
        return self._flag_model

    def _normalize_vectors(self, vectors):
        if not self._normalize:
            return vectors
        import numpy as np

        array = np.asarray(vectors, dtype="float32")
        norms = np.linalg.norm(array, axis=1, keepdims=True)
        norms[norms == 0] = 1.0
        return array / norms

    # ------------------------------------------------------------------ properties

    @property
    def model_name(self) -> str:
        return self._model_name

    @property
    def dimension(self) -> int:
        return self._dimension

    @property
    def supports_sparse(self) -> bool:
        return not self._sparse_failed

    @property
    def max_length(self) -> int:
        return self._max_length

    # ------------------------------------------------------------------ embedding

    def split_documents(self, texts: Sequence[str], *, overlap: int = 0) -> list[list[str]]:
        """Check final ST inputs without truncation; split only oversized texts.

        Slice original strings rather than decoding tokens, preserving citations
        and formatting even when embedding normalization changes the input.
        """
        if not texts:
            return []
        # Do not load a second model for the optional FlagEmbedding backend.
        if self._want_sparse and not self._sparse_failed:
            return super().split_documents(texts, overlap=overlap)
        model = self._load_st()
        tokenizer = model.tokenizer
        limit = model.max_seq_length
        prompt_name = getattr(model, "default_prompt_name", None)
        prefix = (getattr(model, "prompts", None) or {}).get(prompt_name, "")

        def lengths(parts):
            prepared = [prefix + text for text in self._prep(parts)]
            encoded = tokenizer(prepared, add_special_tokens=True, truncation=False,
                                padding=False)
            return [len(ids) for ids in encoded["input_ids"]]

        counts = lengths(texts)
        result = []
        for text, count in zip(texts, counts, strict=True):
            if count <= limit:
                result.append([text])
                continue
            pieces = []
            start = 0
            while start < len(text):
                # Every accepted boundary is measured, including normalization,
                # the default document prompt and special tokens.
                low, high = start + 1, len(text)
                end = start
                while low <= high:
                    middle = (low + high) // 2
                    if lengths([text[start:middle]])[0] <= limit:
                        end = middle
                        low = middle + 1
                    else:
                        high = middle - 1
                if end == start:
                    raise ValueError("Document token budget cannot fit one character; check prompt/limit")
                if end < len(text):
                    lower = start + max(1, (end - start) * 4 // 5)
                    boundary = max(text.rfind("\n", lower, end),
                                   text.rfind("。", lower, end),
                                   text.rfind(". ", lower, end))
                    if boundary >= lower:
                        candidate = boundary + 1
                        if lengths([text[start:candidate]])[0] <= limit:
                            end = candidate
                pieces.append(text[start:end])
                if end == len(text):
                    break
                start = max(start + 1, end - max(0, min(overlap, (end - start) // 2)))
            result.append(pieces)
        return result

    def _dense_via_flag(self, texts: Sequence[str], *, with_sparse: bool):
        model = self._load_flag()
        if model is None:
            return None
        output = model.encode(
            list(texts),
            batch_size=self._batch_size,
            return_dense=True,
            return_sparse=with_sparse,
            return_colbert_vecs=False,
        )
        dense = self._normalize_vectors(output["dense_vecs"])
        vectors = [vector.tolist() for vector in dense]
        if not with_sparse:
            return vectors, None
        sparse = [
            self._lexical_to_sparse(weights) for weights in output["lexical_weights"]
        ]
        return vectors, sparse

    def _dense_via_st(
        self, texts: Sequence[str], *, is_query: bool = False
    ) -> list[list[float]]:
        model = self._load_st()
        extra = {}
        if is_query and self._st_query_prefix:
            extra["prompt"] = self._st_query_prefix
        vectors = model.encode(
            list(texts),
            batch_size=self._batch_size,
            normalize_embeddings=self._normalize,
            convert_to_numpy=True,
            show_progress_bar=False,
            **extra,
        )
        return [vector.tolist() for vector in vectors]

    def embed_documents(self, texts: Sequence[str]) -> list[list[float]]:
        if not texts:
            return []
        dense, _ = self.embed_documents_full(texts)
        return dense

    def embed_documents_full(
        self, texts: Sequence[str]
    ) -> tuple[list[list[float]], list[SparseVector] | None]:
        """Embed documents once, returning dense (and sparse when enabled)."""
        if not texts:
            return [], None
        texts = self._prep(texts)
        if self._want_sparse and not self._sparse_failed:
            result = self._dense_via_flag(texts, with_sparse=True)
            if result is not None:
                return result
        return self._dense_via_st(texts), None

    def embed_query(self, text: str) -> list[float]:
        text = self._prep([text])[0]
        if self._want_sparse and not self._sparse_failed:
            # BGE-M3 is not instruction-tuned: only an explicit literal prompt
            # is applied on this path.
            query = f"{self._query_prompt}{text}" if self._query_prompt else text
            result = self._dense_via_flag([query], with_sparse=False)
            if result is not None:
                return result[0][0]
        return self._dense_via_st([text], is_query=True)[0]

    def embed_query_full(self, text: str) -> tuple[list[float], SparseVector | None]:
        """Embed query once, returning both dense and sparse vectors.

        When sparse is enabled, this runs a single forward pass instead of two
        separate embed_query + embed_query_sparse calls (2-3x faster for hybrid).
        """
        text = self._prep([text])[0]
        if self._want_sparse and not self._sparse_failed:
            # Can only merge into single pass when no literal prompt is set.
            # With a literal prompt, embed_query applies it but embed_sparse doesn't,
            # so we must fall back to separate calls to preserve exact behavior.
            if self._query_prompt:
                # Literal prompt path: fall back to base implementation (two passes).
                return super().embed_query_full(text)
            # Single-pass: compute dense + sparse together.
            result = self._dense_via_flag([text], with_sparse=True)
            if result is not None:
                dense_vecs, sparse_vecs = result
                return dense_vecs[0], sparse_vecs[0] if sparse_vecs else None
        # Dense-only or sparse unavailable.
        return self._dense_via_st([text], is_query=True)[0], None

    def embed_sparse(self, texts: Sequence[str]) -> list[SparseVector] | None:
        if not texts or not self._want_sparse or self._sparse_failed:
            return None
        texts = self._prep(texts)
        result = self._dense_via_flag(texts, with_sparse=True)
        if result is None:
            return None
        return result[1]

    def embed_query_sparse(self, text: str) -> SparseVector | None:
        sparse = self.embed_sparse([text])
        return sparse[0] if sparse else None

    @staticmethod
    def _lexical_to_sparse(lexical_weights: dict) -> SparseVector:
        indices: list[int] = []
        values: list[float] = []
        for token, weight in lexical_weights.items():
            try:
                index = int(token)
            except (TypeError, ValueError):
                continue
            value = float(weight)
            if value == 0.0:
                continue
            indices.append(index)
            values.append(value)
        return SparseVector(indices=indices, values=values)

    def health(self) -> dict:
        status = super().health()
        status["loaded"] = self._st_model is not None or self._flag_model is not None
        status["device"] = self._device
        status["backend"] = (
            "flagembedding"
            if self._flag_model is not None
            else ("sentence-transformers" if self._st_model is not None else "unloaded")
        )
        if self._st_model is not None:
            status["query_prompt"] = self._st_query_prefix or None
            status["max_seq_length"] = getattr(self._st_model, "max_seq_length", None)
        return status
