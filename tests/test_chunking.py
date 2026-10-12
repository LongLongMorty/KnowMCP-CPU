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
