"""Tests for ONNX cross-encoder reranker."""

import pytest

from knowmcp.models import ContentType, SearchResult
from knowmcp.rerank.onnx_cross_encoder import OnnxCrossEncoderReranker

ONNX_MODEL_PATH = "models/bge-reranker-base/onnx/model.int8.onnx"


@pytest.fixture
def onnx_reranker():
    """Create ONNX reranker instance (skip if model not available)."""
    try:
        return OnnxCrossEncoderReranker(onnx_path=ONNX_MODEL_PATH, batch_size=4)
    except Exception as e:
        pytest.skip(f"ONNX model not available: {e}")


def test_onnx_reranker_properties(onnx_reranker):
    """Test basic properties."""
    assert onnx_reranker.name == "onnx-cross-encoder"
    assert ONNX_MODEL_PATH in onnx_reranker.model_name


def test_onnx_reranker_health_before_load(onnx_reranker):
    """Test health check before model load."""
    health = onnx_reranker.health()
    assert health["provider"] == "onnx-cross-encoder"
    assert health["loaded"] is False


def test_onnx_reranker_empty_results(onnx_reranker):
    """Test reranking with empty results."""
    results = onnx_reranker.rerank("test query", [], top_k=5)
    assert results == []


def test_onnx_reranker_single_result(onnx_reranker):
    """Test reranking with single result."""
    result = SearchResult(
        id="test1", text="This is a test document about Python programming.",
        collection="test", source_path="test.txt", relative_path="test.txt",
        content_type=ContentType.TEXT, chunk_index=0, score=0.8,
    )
    reranked = onnx_reranker.rerank("Python programming tutorial", [result], top_k=1)
    assert len(reranked) == 1
    assert reranked[0].id == "test1"
    assert hasattr(reranked[0], "rerank_score")
    assert isinstance(reranked[0].rerank_score, float)


def test_onnx_reranker_multiple_results(onnx_reranker):
    """Test reranking with multiple results."""
    results = [
        SearchResult(
            id=f"test{i}", text=text, collection="test",
            source_path=f"test{i}.txt", relative_path=f"test{i}.txt",
            content_type=ContentType.TEXT, chunk_index=0, score=0.5 + i * 0.1,
        )
        for i, text in enumerate(
            [
                "Python is a programming language.",
                "Java is used for enterprise applications.",
                "JavaScript runs in web browsers.",
                "C++ is used for system programming.",
            ]
        )
    ]
    query = "Python programming"
    reranked = onnx_reranker.rerank(query, results, top_k=2)
    assert len(reranked) == 2
    # First result should be about Python (highest relevance)
    assert "Python" in reranked[0].text
    # All results should have rerank_score
    for result in reranked:
        assert hasattr(result, "rerank_score")
        assert isinstance(result.rerank_score, float)


def test_onnx_reranker_health_after_load(onnx_reranker):
    """Test health check after model load."""
    # Trigger load by reranking
    result = SearchResult(
        id="test1", text="test", collection="test",
        source_path="test.txt", relative_path="test.txt",
        content_type=ContentType.TEXT, chunk_index=0, score=0.5,
    )
    onnx_reranker.rerank("test", [result], top_k=1)
    health = onnx_reranker.health()
    assert health["loaded"] is True
