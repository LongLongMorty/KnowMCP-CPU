from __future__ import annotations

from knowmcp.chunking import ChunkSplitter
from knowmcp.parsers.base import TextBlock


def test_short_block_single_chunk():
    splitter = ChunkSplitter(chunk_size=100, chunk_overlap=10)
    chunks = splitter.split([TextBlock(text="hello world", metadata={})])
    assert len(chunks) == 1
    assert chunks[0].text == "hello world"


def test_long_block_splits_with_overlap():
    splitter = ChunkSplitter(chunk_size=50, chunk_overlap=10)
    text = "paragraph one.\n\nparagraph two.\n\nparagraph three.\n\nparagraph four."
    chunks = splitter.split([TextBlock(text=text, metadata={"heading": "x"})])
    assert len(chunks) > 1
    assert all(len(chunk.text) <= 50 for chunk in chunks)
    assert chunks[0].metadata["heading"] == "x"
    assert chunks[0].metadata["part"] == 0


def test_overlap_must_be_smaller_than_size():
    import pytest

    with pytest.raises(ValueError):
        ChunkSplitter(chunk_size=10, chunk_overlap=10)


def test_table_context_header_repeats_on_every_chunk():
    splitter = ChunkSplitter(chunk_size=120, chunk_overlap=10)
    block = TextBlock(
        text="x" * 300,
        metadata={
            "table_context": {
                "unit": "万元",
                "currency": "CNY",
                "footnotes": ["注1：测试"],
            }
        },
    )
    chunks = splitter.split([block])
    assert len(chunks) > 1
    assert all("单位：万元" in chunk.text for chunk in chunks)
    assert all(chunk.metadata["context_header"] for chunk in chunks)
    assert all(len(chunk.text) <= 120 for chunk in chunks)


def test_table_context_header_can_be_disabled():
    splitter = ChunkSplitter(chunk_size=100, chunk_overlap=10, table_context_header=False)
    block = TextBlock(
        text="hello world",
        metadata={"table_context": {"unit": "万元"}},
    )
    chunks = splitter.split([block])
    assert chunks[0].text == "hello world"
    assert "context_header" not in chunks[0].metadata
