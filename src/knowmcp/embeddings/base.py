from __future__ import annotations

from abc import ABC, abstractmethod
from collections.abc import Sequence
from dataclasses import dataclass


@dataclass(slots=True)
class SparseVector:
    indices: list[int]
    values: list[float]


class EmbeddingProvider(ABC):
    """Abstract embedding backend.

    Implement this class to plug in any model (BGE-M3, Qwen3-Embedding,
    Qwen2.5-Coder-Embedding, remote APIs, ...). The rest of the system depends
    only on this interface, so switching models is a configuration change.
    """

    @property
    @abstractmethod
    def model_name(self) -> str: ...

    @property
    @abstractmethod
    def dimension(self) -> int: ...

    @property
    def supports_sparse(self) -> bool:
        return False

    @abstractmethod
    def embed_documents(self, texts: Sequence[str]) -> list[list[float]]: ...

    @abstractmethod
    def embed_query(self, text: str) -> list[float]: ...

    def embed_sparse(self, texts: Sequence[str]) -> list[SparseVector] | None:
        return None

    def embed_query_sparse(self, text: str) -> SparseVector | None:
        return None

    def embed_documents_full(
        self, texts: Sequence[str]
    ) -> tuple[list[list[float]], list[SparseVector] | None]:
        """Embed documents, returning dense and (optional) sparse vectors.

        Providers that can compute both in a single pass should override this to
        avoid running the model twice.
        """
        dense = self.embed_documents(texts)
        sparse = self.embed_sparse(texts) if self.supports_sparse else None
        return dense, sparse

    def embed_query_full(self, text: str) -> tuple[list[float], SparseVector | None]:
        """Embed query, returning dense and (optional) sparse vectors in one pass.

        Providers that can compute both in a single pass should override this to
        avoid running the model twice.
        """
        dense = self.embed_query(text)
        sparse = self.embed_query_sparse(text) if self.supports_sparse else None
        return dense, sparse

    @property
    def max_length(self) -> int:
        return 8192

    def split_documents(self, texts: Sequence[str], *, overlap: int = 0) -> list[list[str]]:
        """Return length-safe original-text pieces (unsupported backends pass through)."""
        return [[text] for text in texts]

    def health(self) -> dict:
        return {
            "provider": type(self).__name__,
            "model": self.model_name,
            "dimension": self.dimension,
            "supports_sparse": self.supports_sparse,
        }
