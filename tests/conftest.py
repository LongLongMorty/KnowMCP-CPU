from __future__ import annotations

import pytest

from knowmcp.app import App
from knowmcp.config import (
    EmbeddingSettings,
    IndexingSettings,
    OcrSettings,
    QdrantSettings,
    Settings,
)


@pytest.fixture
def settings(tmp_path):
    return Settings(
        _env_file=None,  # keep tests hermetic (ignore the repo .env)
        data_dir=tmp_path / "data",
        qdrant=QdrantSettings(location=":memory:"),
        embedding=EmbeddingSettings(provider="hashing", hash_dimension=256),
        indexing=IndexingSettings(chunk_size=200, chunk_overlap=40),
        ocr=OcrSettings(enabled=False),
    )


@pytest.fixture
def app(settings):
    instance = App(settings)
    yield instance
    instance.close()


@pytest.fixture
def corpus(tmp_path):
    root = tmp_path / "corpus"
    root.mkdir()
    (root / "knowmcp.md").write_text(
        "# KnowMCP\n\n"
        "KnowMCP is a local knowledge base exposed to agents over MCP.\n\n"
        "## Retrieval\n\nIt supports semantic and keyword mixed retrieval.\n",
        encoding="utf-8",
    )
    (root / "cooking.md").write_text(
        "# Cooking\n\nHow to boil pasta and prepare tomato sauce.\n",
        encoding="utf-8",
    )
    return root
