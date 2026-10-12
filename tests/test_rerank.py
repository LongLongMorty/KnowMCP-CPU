from __future__ import annotations

from knowmcp.models import ContentType, SearchResult
from knowmcp.rerank.lexical import LexicalReranker


def _result(identifier: str, text: str, score: float) -> SearchResult:
    return SearchResult(
        id=identifier,
        score=score,
        text=text,
        collection="c",
        source_path=f"{identifier}.md",
        relative_path=f"{identifier}.md",
        content_type=ContentType.MARKDOWN,
        chunk_index=0,
    )


def test_lexical_reranker_promotes_term_overlap():
    reranker = LexicalReranker(alpha=0.2)
    candidates = [
        _result("a", "unrelated cooking notes about pasta", 0.9),
        _result("b", "local knowledge base retrieval for agents", 0.5),
    ]
    ordered = reranker.rerank("local knowledge base", candidates, top_k=2)
    assert ordered[0].id == "b"
    assert ordered[0].rerank_score is not None


def test_lexical_reranker_respects_top_k():
    reranker = LexicalReranker()
    candidates = [_result(str(i), f"text {i}", 0.1 * i) for i in range(5)]
    ordered = reranker.rerank("text", candidates, top_k=2)
    assert len(ordered) == 2
