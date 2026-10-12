from __future__ import annotations

import hashlib
import math
from collections.abc import Sequence

from ..text import normalize, tokenize
from .base import EmbeddingProvider, SparseVector

_SPARSE_SPACE = 2_000_003


def _hash64(token: str) -> int:
    digest = hashlib.blake2b(token.encode("utf-8"), digest_size=8).digest()
    return int.from_bytes(digest, "big")


class HashingEmbeddingProvider(EmbeddingProvider):
    """Deterministic, dependency-free provider for tests and offline smoke runs.

    Dense vectors are L2-normalized bag-of-hashed-tokens; sparse vectors use
    saturated term frequency. Sharing tokens yields non-zero similarity, which
    is enough to exercise the full index/search pipeline without a GPU.
    """

    def __init__(self, dimension: int = 512, normalize_text: bool = True) -> None:
        self._dimension = max(8, dimension)
        self._normalize_text = normalize_text

    def _prep(self, text: str) -> str:
        return normalize(text) if self._normalize_text else text

    @property
    def model_name(self) -> str:
        return "hashing-tf"

    @property
    def dimension(self) -> int:
        return self._dimension

    @property
    def supports_sparse(self) -> bool:
        return True

    @property
    def max_length(self) -> int:
        return 100_000

    def _dense(self, text: str) -> list[float]:
        vector = [0.0] * self._dimension
        for token in tokenize(self._prep(text)):
            index = _hash64(token) % self._dimension
            vector[index] += 1.0
        norm = math.sqrt(sum(value * value for value in vector))
        if norm > 0:
            vector = [value / norm for value in vector]
        return vector

    def _sparse(self, text: str) -> SparseVector:
        counts: dict[int, int] = {}
        for token in tokenize(self._prep(text)):
            index = _hash64(token) % _SPARSE_SPACE
            counts[index] = counts.get(index, 0) + 1
        indices = list(counts.keys())
        values = [1.0 + math.log(count) for count in counts.values()]
        return SparseVector(indices=indices, values=values)

    def embed_documents(self, texts: Sequence[str]) -> list[list[float]]:
        return [self._dense(text) for text in texts]

    def embed_query(self, text: str) -> list[float]:
        return self._dense(text)

    def embed_sparse(self, texts: Sequence[str]) -> list[SparseVector]:
        return [self._sparse(text) for text in texts]

    def embed_query_sparse(self, text: str) -> SparseVector:
        return self._sparse(text)
