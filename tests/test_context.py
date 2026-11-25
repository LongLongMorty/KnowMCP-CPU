from __future__ import annotations

import pytest

from knowmcp.models import Chunk, ContentType
from knowmcp.services.retrieval import RetrievalService
from knowmcp.table_quality import structured_quality, unknown_quality
from knowmcp.vectorstore import QdrantVectorStore, SqliteVectorStore


@pytest.fixture(params=["sqlite", "qdrant"])
def context_store(request, tmp_path):
    store = (SqliteVectorStore(tmp_path / "context.db") if request.param == "sqlite"
             else QdrantVectorStore(location=":memory:"))
    for name in ("a", "b"):
        store.ensure_collection(name, dense_dim=2)
    yield store
    store.close()


def chunk(i, source="doc.pdf", version="v1", collection="a"):
    return Chunk(id=Chunk.make_id(collection, source, version, i), text=str(i) * 20,
                 collection=collection, source_path=source, relative_path=source,
                 content_type=ContentType.DOCUMENT, chunk_index=i, file_hash=version,
                 metadata={"page": i + 1}, indexed_at=1000)


def test_neighbors_are_ordered_and_isolated(context_store):
    chunks = [chunk(i) for i in range(5)]
    chunks += [chunk(2, source="other.pdf"), chunk(2, version="v2"), chunk(2, collection="b")]
    context_store.upsert(chunks[:-1], [[1, 0]] * (len(chunks)-1))
    context_store.upsert(chunks[-1:], [[1, 0]])
    result = context_store.read_context("a", chunks[2].id, 1, 1)
    assert [r.chunk_index for r in result] == [1, 2, 3]
    assert all(r.source_path == "doc.pdf" for r in result)
    assert result[1].id == chunks[2].id
    assert result[1].model_dump()["citation"]["location"] == {"page": 3}
    assert result[1].matched_by == "context"
    assert context_store.read_context("b", chunks[2].id, 1, 1) == []
    context_store.delete_by_source("a", "doc.pdf")
    assert context_store.read_context("a", chunks[2].id, 1, 1) == []


def test_context_budget_preserves_anchor(context_store):
    chunks = [chunk(i) for i in range(3)]
    context_store.upsert(chunks, [[1, 0]] * len(chunks))
    service = RetrievalService(None, context_store, max_response_chars=25)
    result = service.read_context("a", chunks[1].id, max_chars=100)
    assert result["truncated"]
    assert sum(len(r["text"]) for r in result["results"]) == 25
    anchor = next(r for r in result["results"] if r["id"] == chunks[1].id)
    assert anchor["text"] == chunks[1].text
    assert not anchor["truncated"]
    clipped = service.read_context("a", chunks[1].id, max_chars=5)
    assert clipped["results"][0]["id"] == chunks[1].id
    assert clipped["results"][0]["truncated"]
    assert service.read_context("missing", chunks[1].id)["status"] == "not_found"
    with pytest.raises(ValueError):
        service.read_context("a", chunks[1].id, before=6)
    with pytest.raises(ValueError):
        service.read_context("a", chunks[1].id, max_chars=0)


def test_context_anchor_removed_during_backend_read(context_store, monkeypatch):
    chunks = [chunk(i) for i in range(3)]
    context_store.upsert(chunks, [[1, 0]] * len(chunks))
    neighbors = context_store.read_context("a", chunks[1].id, 1, 1)
    monkeypatch.setattr(context_store, "read_context",
                        lambda *args: [r for r in neighbors if r.id != chunks[1].id])
    result = RetrievalService(None, context_store).read_context("a", chunks[1].id)
    assert result["status"] == "not_found"
    assert result["results"] == []


@pytest.mark.asyncio
async def test_mcp_context_tool(app, monkeypatch):
    from knowmcp import server

    monkeypatch.setattr(server, "get_app", lambda: app)
    app.pipeline.add_text("a", "Evidence for a local agent.", source="notes.txt")
    result = await server.search("a", "local agent")
    citation = result["results"][0]["citation"]
    context = await server.read_context("a", citation["chunk_id"])
    assert context["status"] == "ok"
    # The quote is query-specific; read_context has no query.
    search_citation = dict(citation)
    context_citation = dict(context["results"][0]["citation"])
    for payload in (search_citation, context_citation):
        payload.pop("quote", None)
        payload.pop("quote_span", None)
    assert context_citation == search_citation
    tools = await server.mcp.list_tools()
    assert "read_context" in {tool.name for tool in tools}


def test_index_stage_times_do_not_depend_on_progress(app, corpus):
    reports = []
    stats = app.pipeline.index_path("timed", corpus,
                                    progress=lambda *args: reports.append(args))
    assert stats.files_indexed == 2
    assert set(stats.phase_seconds) == {"scan", "parse_chunk", "embed_store"}
    assert all(value >= 0 for value in stats.phase_seconds.values())
    assert sum(stats.phase_seconds.values()) <= stats.elapsed_seconds + 0.003
    assert {args[2] for args in reports} == {"parse", "embed"}


def test_citation_location_exposes_table_fields():
    from knowmcp.models import ContentType, SearchResult

    result = SearchResult(
        id="c1", text="t", score=1.0, collection="c", source_path="a.pdf",
        relative_path="a.pdf", content_type=ContentType.DOCUMENT, chunk_index=0,
        metadata={"kind": "table", "table_source": "pdf", "table_id": "page:2:table:1",
                  "page": 2, "table_index": 1, "row_labels": ["合计"],
                  "col_labels": ["期末"], "table_header": "x"},
    )
    assert result.citation["location"] == {
        "page": 2, "table_id": "page:2:table:1", "table_source": "pdf",
        "table_index": 1, "row_labels": ["合计"], "col_labels": ["期末"],
        "table_quality": unknown_quality("pdf"),
    }


def test_citation_location_exposes_docx_table_fields():
    from knowmcp.models import ContentType, SearchResult

    result = SearchResult(
        id="c2", text="t", score=1.0, collection="c", source_path="a.docx",
        relative_path="a.docx", content_type=ContentType.DOCUMENT, chunk_index=0,
        metadata={"kind": "table", "table_source": "docx", "table_id": "docx:table:0",
                  "table_index": 0, "heading": "Overview",
                  "row_labels": ["收入"], "col_labels": ["本期"]},
    )
    assert result.citation["location"] == {
        "heading": "Overview", "table_id": "docx:table:0",
        "table_source": "docx", "table_index": 0,
        "row_labels": ["收入"], "col_labels": ["本期"],
        "table_quality": structured_quality("docx"),
    }


def test_citation_derives_image_table_quality_from_old_metadata():
    from knowmcp.models import ContentType, SearchResult

    result = SearchResult(
        id="c3", text="t", score=1.0, collection="c", source_path="table.png",
        relative_path="table.png", content_type=ContentType.IMAGE, chunk_index=0,
        metadata={
            "kind": "image",
            "table_grid": {
                "n_rows": 5,
                "n_cols": 8,
                "confidence": 0.792,
                "needs_review": False,
                "row_density": 0.31,
            },
        },
    )
    quality = result.citation["location"]["table_quality"]
    assert quality["status"] == "review"
    assert quality["reasons"] == ["image_table_review_policy", "low_row_density"]
    assert quality["source"] == "image_grid"


def test_citation_exposes_quote_span():
    from knowmcp.models import ContentType, SearchResult

    result = SearchResult(
        id="q1", text="text with 收入 100", score=1.0, collection="c",
        source_path="a.md", relative_path="a.md",
        content_type=ContentType.DOCUMENT, chunk_index=0,
        quote="收入 100", quote_start=10, quote_end=18,
    )
    assert result.citation["quote"] == "收入 100"
    assert result.citation["quote_span"] == [10, 18]


def test_citation_location_exposes_image_table_bbox():
    from knowmcp.models import ContentType, SearchResult

    result = SearchResult(
        id="c4", text="t", score=1.0, collection="c", source_path="table.png",
        relative_path="table.png", content_type=ContentType.IMAGE, chunk_index=0,
        metadata={
            "kind": "image",
            "table_bbox": [10.0, 20.0, 300.0, 400.0],
            "image_size": [640, 480],
        },
    )
    location = result.citation["location"]
    assert location["table_bbox"] == [10.0, 20.0, 300.0, 400.0]
    assert location["image_size"] == [640, 480]
