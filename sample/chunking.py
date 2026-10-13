"""示例代码：中文文本分块（chunking）与 RRF 融合的极简实现。

用于演示 KnowMCP 对代码文件的解析（tree-sitter 会捕获函数与类定义）。
"""

from __future__ import annotations


def chunk_text(text: str, size: int = 1000, overlap: int = 200) -> list[str]:
    """按字符窗口切块，块之间保留 overlap 个字符的重叠。"""
    chunks: list[str] = []
    step = max(1, size - overlap)
    for start in range(0, len(text), step):
        piece = text[start : start + size]
        if piece:
            chunks.append(piece)
        if start + size >= len(text):
            break
    return chunks


def rrf_fuse(rankings: list[list[str]], k: int = 60) -> list[str]:
    """Reciprocal Rank Fusion：融合多路召回结果。

    score(doc) = sum over lists of 1 / (k + rank(doc))
    """
    scores: dict[str, float] = {}
    for ranking in rankings:
        for rank, doc in enumerate(ranking, start=1):
            scores[doc] = scores.get(doc, 0.0) + 1.0 / (k + rank)
    return [doc for doc, _ in sorted(scores.items(), key=lambda kv: kv[1], reverse=True)]
