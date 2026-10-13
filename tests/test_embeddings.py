from __future__ import annotations

import pytest

from knowmcp.config import EmbeddingSettings
from knowmcp.embeddings import build_embedding_provider
from knowmcp.embeddings.bge import BgeM3EmbeddingProvider, resolve_query_prompt_name
from knowmcp.embeddings.cache import CachedEmbeddingProvider
from knowmcp.embeddings.hashing import HashingEmbeddingProvider
from knowmcp.text import normalize


def test_normalize_strips_emoji_and_collapses_whitespace():
    assert normalize("hello   world\n\t😀") == "hello world"
    assert normalize("   ") == ""
    assert normalize("") == ""


def test_bge_prep_respects_normalize_text_flag():
    on = BgeM3EmbeddingProvider(normalize_text=True)
    assert on._prep(["x   y 😀"]) == ["x y"]
    off = BgeM3EmbeddingProvider(normalize_text=False)
    assert off._prep(["x   y"]) == ["x   y"]


def test_dense_dimension_and_normalization():
    provider = HashingEmbeddingProvider(dimension=128)
    vector = provider.embed_query("local knowledge base")
    assert len(vector) == 128
    norm = sum(value * value for value in vector) ** 0.5
    assert abs(norm - 1.0) < 1e-6


def test_similar_text_scores_higher_than_unrelated():
    provider = HashingEmbeddingProvider(dimension=512)
    base = provider.embed_query("local knowledge base for agents")
    similar = provider.embed_query("knowledge base for local agents")
    different = provider.embed_query("cooking pasta tomato sauce")
    def dot(a, b):
        return sum(x * y for x, y in zip(a, b, strict=True))
    assert dot(base, similar) > dot(base, different)


def test_sparse_vectors_present():
    provider = HashingEmbeddingProvider(dimension=64)
    sparse = provider.embed_query_sparse("hello world hello")
    assert sparse is not None
    assert len(sparse.indices) == len(sparse.values)
    assert sparse.values


class _CountingProvider(HashingEmbeddingProvider):
    def __init__(self) -> None:
        super().__init__(dimension=64)
        self.dense_calls = 0

    def embed_query(self, text: str) -> list[float]:
        self.dense_calls += 1
        return super().embed_query(text)


def test_query_cache_reuses_vectors():
    inner = _CountingProvider()
    cached = CachedEmbeddingProvider(inner, maxsize=4)
    cached.embed_query("hello")
    cached.embed_query("hello")
    assert inner.dense_calls == 1
    cached.embed_documents(["hello"])
    assert inner.dense_calls == 1


def test_cache_reports_health():
    cached = CachedEmbeddingProvider(HashingEmbeddingProvider(dimension=32), maxsize=8)
    cached.embed_query("x")
    assert cached.health()["cache"]["dense_entries"] == 1


def test_generic_st_provider_forces_dense_only():
    provider = build_embedding_provider(
        EmbeddingSettings(
            provider="sentence-transformers",
            model_name="some/model",
            sparse=True,
            cache_size=0,
        )
    )
    assert provider.model_name == "some/model"
    assert provider.supports_sparse is False  # generic ST alias never uses BGE sparse


class _FakeSTModel:
    """Stand-in for SentenceTransformer that records encode() kwargs."""

    def __init__(self, prompts: dict[str, str]) -> None:
        self.prompts = prompts
        self.calls: list[dict] = []

    def encode(self, texts, **kwargs):
        import numpy as np

        self.calls.append({"texts": list(texts), **kwargs})
        return np.ones((len(texts), 4), dtype="float32")


_HARRIER_PROMPTS = {
    "web_search_query": "Instruct: web search\nQuery: ",
    "sts_query": "Instruct: sts\nQuery: ",
}


def _st_provider(prompts: dict[str, str], **kwargs) -> tuple[BgeM3EmbeddingProvider, _FakeSTModel]:
    provider = BgeM3EmbeddingProvider(model_name="fake/model", sparse=False, **kwargs)
    fake = _FakeSTModel(prompts)
    provider._st_query_prefix = provider._resolve_st_prefix(fake)
    provider._st_model = fake
    return provider, fake


def test_auto_query_prompt_applies_to_queries_only():
    provider, fake = _st_provider(_HARRIER_PROMPTS)
    provider.embed_query("草鱼产量")
    provider.embed_documents(["草鱼 2024 年产量 616 万 t"])
    assert fake.calls[0]["prompt"] == _HARRIER_PROMPTS["web_search_query"]
    assert "prompt" not in fake.calls[1]
    assert provider.health()["query_prompt"] == _HARRIER_PROMPTS["web_search_query"]


def test_query_prompt_none_and_explicit_name():
    provider, fake = _st_provider(_HARRIER_PROMPTS, query_prompt_name="none")
    provider.embed_query("q")
    assert "prompt" not in fake.calls[0]

    provider, fake = _st_provider(_HARRIER_PROMPTS, query_prompt_name="sts_query")
    provider.embed_query("q")
    assert fake.calls[0]["prompt"] == _HARRIER_PROMPTS["sts_query"]


def test_literal_query_prompt_overrides_name():
    provider, fake = _st_provider(_HARRIER_PROMPTS, query_prompt="查询：")
    provider.embed_query("q")
    assert fake.calls[0]["prompt"] == "查询："


def test_model_without_prompts_gets_no_prefix():
    provider, fake = _st_provider({})
    provider.embed_query("q")
    assert "prompt" not in fake.calls[0]


def test_unknown_query_prompt_name_raises():
    with pytest.raises(ValueError, match="not defined"):
        resolve_query_prompt_name(_HARRIER_PROMPTS, "missing")
    assert resolve_query_prompt_name({"query": "q: ", "passage": "p: "}) == "query"


def test_auto_skips_empty_placeholder_prompts():
    # sentence-transformers injects empty "query"/"document" into every model.
    prompts = {"query": "", "document": "", **_HARRIER_PROMPTS}
    assert resolve_query_prompt_name(prompts) == "web_search_query"
    assert resolve_query_prompt_name({"query": "", "document": ""}) is None


def test_factory_wraps_with_cache():
    provider = build_embedding_provider(
        EmbeddingSettings(provider="hashing", cache_size=8)
    )
    assert isinstance(provider, CachedEmbeddingProvider)
    # Priority scheduling is on by default, so even with cache_size=0 we get priority wrapper.
    disabled = build_embedding_provider(
        EmbeddingSettings(provider="hashing", cache_size=0)
    )
    # Unwrap priority to check inner.
    from knowmcp.embeddings.priority import PriorityEmbeddingProvider

    assert isinstance(disabled, PriorityEmbeddingProvider)
    assert isinstance(disabled.inner, HashingEmbeddingProvider)


class _CountingFullProvider(HashingEmbeddingProvider):
    def __init__(self) -> None:
        super().__init__(dimension=64)
        self.texts_embedded = 0

    def embed_documents_full(self, texts):
        self.texts_embedded += len(texts)
        return super().embed_documents_full(texts)


def test_disk_cache_reuses_and_persists(tmp_path):
    from knowmcp.embeddings.disk_cache import (
        DiskCachedEmbeddingProvider,
        EmbeddingDiskCache,
    )

    inner = _CountingFullProvider()
    provider = DiskCachedEmbeddingProvider(
        inner, cache=EmbeddingDiskCache(tmp_path / "c.db", fingerprint="fp")
    )
    provider.embed_documents_full(["alpha", "beta"])
    provider.embed_documents_full(["alpha", "beta"])
    assert inner.texts_embedded == 2  # second call fully cached
    provider.close()

    fresh = _CountingFullProvider()
    reopened = DiskCachedEmbeddingProvider(
        fresh, cache=EmbeddingDiskCache(tmp_path / "c.db", fingerprint="fp")
    )
    reopened.embed_documents_full(["alpha"])
    assert fresh.texts_embedded == 0  # survives reopen
    reopened.close()


def test_disk_cache_fingerprint_isolates_namespaces(tmp_path):
    from knowmcp.embeddings.disk_cache import (
        DiskCachedEmbeddingProvider,
        EmbeddingDiskCache,
    )

    inner = _CountingFullProvider()
    a = EmbeddingDiskCache(tmp_path / "c.db", fingerprint="fp-a")
    DiskCachedEmbeddingProvider(inner, cache=a).embed_documents_full(["x"])
    assert inner.texts_embedded == 1

    inner.texts_embedded = 0
    b = EmbeddingDiskCache(tmp_path / "c.db", fingerprint="fp-b")
    DiskCachedEmbeddingProvider(inner, cache=b).embed_documents_full(["x"])
    assert inner.texts_embedded == 1  # different fingerprint => miss
    a.close()
    b.close()


def test_disk_cache_roundtrips_sparse(tmp_path):
    from knowmcp.embeddings.disk_cache import (
        DiskCachedEmbeddingProvider,
        EmbeddingDiskCache,
    )

    provider = DiskCachedEmbeddingProvider(
        _CountingFullProvider(),
        cache=EmbeddingDiskCache(tmp_path / "c.db", fingerprint="fp"),
    )
    dense, sparse = provider.embed_documents_full(["hello world hello"])
    assert sparse is not None and sparse[0].indices
    dense2, sparse2 = provider.embed_documents_full(["hello world hello"])
    assert dense2[0] == pytest.approx(dense[0], abs=1e-6)
    assert sparse2[0].indices == sparse[0].indices
    assert sparse2[0].values == pytest.approx(sparse[0].values, abs=1e-6)
    provider.close()


def test_factory_wraps_with_disk_cache_only_with_dir(tmp_path):
    from knowmcp.embeddings.disk_cache import DiskCachedEmbeddingProvider

    with_dir = build_embedding_provider(
        EmbeddingSettings(provider="hashing", disk_cache=True, cache_size=0),
        cache_dir=tmp_path,
    )
    assert isinstance(with_dir, DiskCachedEmbeddingProvider)
    with_dir.close()
    without = build_embedding_provider(
        EmbeddingSettings(provider="hashing", disk_cache=True, cache_size=0)
    )
    assert not isinstance(without, DiskCachedEmbeddingProvider)
    off = build_embedding_provider(
        EmbeddingSettings(provider="hashing", disk_cache=False, cache_size=0),
        cache_dir=tmp_path,
    )
    assert not isinstance(off, DiskCachedEmbeddingProvider)


class _QueryFullTrackingProvider(HashingEmbeddingProvider):
    def __init__(self) -> None:
        super().__init__(dimension=64)
        self.full_calls = 0
        self.query_calls = 0
        self.sparse_calls = 0

    def embed_query_full(self, text):
        self.full_calls += 1
        # A true single-pass provider does not route through embed_query /
        # embed_query_sparse; the disk wrapper must not split it.
        return self._dense(text), self._sparse(text)

    def embed_query(self, text):
        self.query_calls += 1
        return super().embed_query(text)

    def embed_query_sparse(self, text):
        self.sparse_calls += 1
        return super().embed_query_sparse(text)


def test_disk_cache_preserves_query_full_single_pass(tmp_path):
    from knowmcp.embeddings.disk_cache import (
        DiskCachedEmbeddingProvider,
        EmbeddingDiskCache,
    )

    inner = _QueryFullTrackingProvider()
    provider = DiskCachedEmbeddingProvider(
        inner, cache=EmbeddingDiskCache(tmp_path / "c.db", fingerprint="fp")
    )
    dense, sparse = provider.embed_query_full("query text")
    assert dense and sparse is not None and sparse.indices
    assert inner.full_calls == 1  # single pass preserved through the disk layer
    assert inner.query_calls == 0
    assert inner.sparse_calls == 0
    provider.close()


def test_embedding_fingerprint_changes_with_model_config():
    from knowmcp.embeddings import embedding_fingerprint

    base = EmbeddingSettings(provider="hashing", hash_dimension=128)
    assert embedding_fingerprint(base) == embedding_fingerprint(base)
    assert embedding_fingerprint(base) != embedding_fingerprint(
        EmbeddingSettings(provider="hashing", hash_dimension=256)
    )
    assert embedding_fingerprint(base) != embedding_fingerprint(
        EmbeddingSettings(provider="hashing", hash_dimension=128, normalize_text=False)
    )


class _FakeSentenceTransformer:
    """Stands in for a 512-position model such as bge-small-zh-v1.5."""

    def __init__(self, *args, **kwargs) -> None:
        self.max_seq_length = 512
        self.prompts: dict = {}

    def get_embedding_dimension(self) -> int:
        return 512


def test_st_max_length_clamped_to_model_limit(monkeypatch):
    sentence_transformers = pytest.importorskip("sentence_transformers")

    monkeypatch.setattr(sentence_transformers, "SentenceTransformer", _FakeSentenceTransformer)
    provider = BgeM3EmbeddingProvider(model_name="fake", sparse=False, max_length=8192)
    model = provider._load_st()
    assert model.max_seq_length == 512  # 8192 would crash on long chunks
    short = BgeM3EmbeddingProvider(model_name="fake", sparse=False, max_length=256)
    assert short._load_st().max_seq_length == 256
