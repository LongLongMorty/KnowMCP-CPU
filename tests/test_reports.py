from __future__ import annotations

import asyncio
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from starlette.testclient import TestClient

from knowmcp.indexing.state import IndexState
from knowmcp.models import ContentType
from knowmcp.parsers.base import TextBlock
from knowmcp.reports import ReportPatch, ReportService, infer_report, report_id
from knowmcp.webui import create_web_app


def add_report(state, year="2024/25", kind="annual", source="a.pdf", entity="Lenovo Limited"):
    metadata = {"entity": entity, "entity_aliases": ["Lenovo"], "fiscal_year": year,
                "report_type": kind, "title": source}
    state.record("reports", source, "hash", chunk_count=1,
                 content_type=ContentType.DOCUMENT, mtime=0, size=1)
    key = report_id("reports", source)
    state.save_report("reports", key, source, "hash", metadata)
    return key


@pytest.fixture
def service(app, settings):
    retrieval = Mock(_embedding=SimpleNamespace(supports_sparse=False))
    retrieval.search.return_value = []
    return ReportService(app.state, retrieval, settings)


@pytest.mark.parametrize("query,action", [
    ("Lenovo 2024/25 annual report revenue", "search"),
    ("Lenovo 2025 revenue", "needs_selection"),
    ("2024/25 annual report revenue", "needs_selection"),
    ("Lenovo 2024/25 revenue", "needs_selection"),
    ("Lenovo 2024/25 annual report at 2025-03-31", "needs_selection"),
    ("Lenovo 2023/24 annual report revenue", "no_match"),
])
def test_confidence_controls_search(app, service, query, action):
    add_report(app.state)
    result = service.search("reports", query)
    assert result["scope"]["action"] == action
    assert service.retrieval.search.call_count == (action == "search")


def test_manual_selection_exact_source_and_conflicts(app, service):
    key = add_report(app.state)
    add_report(app.state, year="2025/26", source="b.pdf")
    result = service.search("reports", "revenue", report_ids=[key])
    assert result["scope"]["selection"] == "manual"
    assert service.retrieval.search.call_args.kwargs["search_filter"].sources == ["a.pdf"]
    service.retrieval.search.reset_mock()
    assert service.search("reports", "2025/26 revenue", report_ids=[key])["scope"]["action"] == "conflict"
    service.retrieval.search.assert_not_called()
    with pytest.raises(ValueError, match="Unknown"):
        service.search("reports", "revenue", report_ids=["foreign-id"])


def test_duplicates_unknown_and_cross_year_require_selection(app, service):
    first = add_report(app.state)
    add_report(app.state, year=None, source="unknown.pdf")
    assert service.resolve("reports", "Lenovo 2024/25 annual report")["action"] == "needs_selection"
    second = add_report(app.state, year="2025/26", source="b.pdf")
    result = service.resolve("reports", "Lenovo 2024/25 and 2025/26 annual report")
    assert result["action"] == "needs_selection"
    assert len(result["candidates"]) == 3
    assert service.resolve("reports", "compare revenue", [first, second])["action"] == "search"
    assert service.resolve("reports", "2024/25 and 2025/26 revenue", [first])["action"] == "conflict"


def test_missing_catalog_and_invalid_parameters(service):
    assert service.search("missing", "revenue")["scope"]["action"] == "needs_catalog"
    service.retrieval.search.assert_not_called()
    for kwargs in ({"limit": 0}, {"limit": 101}, {"mode": "invalid"}, {"report_ids": []}):
        with pytest.raises(ValueError):
            service.search("missing", "revenue", **kwargs)


def test_mcp_report_tools_registered_with_selection_schema():
    from knowmcp.server import mcp

    tools = {tool.name: tool for tool in asyncio.run(mcp.list_tools())}
    assert {"list_reports", "update_report", "refresh_reports", "search_reports"} <= tools.keys()
    assert "report_ids" in tools["search_reports"].inputSchema["properties"]


def test_cover_does_not_use_later_comparative_years():
    metadata = infer_report([
        TextBlock(text="Lenovo Limited\n2024/25 Annual Report", metadata={"page": 1}),
        TextBlock(text="2023/24 Interim Report", metadata={"page": 10}),
    ])
    assert metadata["fiscal_year"] == "2024/25"
    assert metadata["entity"] == "Lenovo Limited"
    ambiguous = infer_report([TextBlock(text="2024/25 and 2023/24 Annual Report")])
    assert ambiguous["fiscal_year"] is None


def test_overrides_survive_restart_and_same_hash_but_not_replacement(tmp_path, settings):
    path = tmp_path / "manifest.db"
    state = IndexState(path)
    key = add_report(state)
    service = ReportService(state, None, settings)
    service.update_report("reports", key, {"entity": "Corrected", "fiscal_year": "2025/26"})
    add_report(state)
    state.save_report("reports", key, "a.pdf", "hash", None)
    state.close()
    state = IndexState(path)
    try:
        service = ReportService(state, None, settings)
        record = service.list_reports("reports")["reports"][0]
        assert record["entity"] == "Corrected"
        assert record["entity_aliases"] == []
        assert record["fiscal_year"] == "2025/26"
        state.record("reports", "a.pdf", "new-hash", chunk_count=1,
                     content_type=ContentType.DOCUMENT, mtime=0, size=2)
        assert service.list_reports("reports")["count"] == 0
        state.save_report("reports", key, "a.pdf", "new-hash", {"fiscal_year": "2026/27"})
        record = service.list_reports("reports")["reports"][0]
        assert record["manually_corrected_fields"] == []
        state.remove("reports", "a.pdf")
        assert service.list_reports("reports")["count"] == 0
    finally:
        state.close()


@pytest.mark.parametrize("metadata", [{"fiscal_year": "2024"}, {"fiscal_year": "2024/26"},
                                        {"entity": " "}, {"report_type": "quarterly"},
                                        {"entity_aliases": [""]}, {"invented": "field"}])
def test_reject_invalid_metadata(metadata):
    with pytest.raises(ValueError):
        ReportPatch.model_validate(metadata)


def test_real_index_catalog_refresh_and_http_boundary(app, settings, tmp_path, monkeypatch):
    import pymupdf

    pdf = tmp_path / "annual.pdf"
    with pymupdf.open() as doc:
        doc.new_page().insert_text((40, 60), "Lenovo Limited\n2024/25 Annual Report\nRevenue grew rapidly.")
        doc.save(pdf)
    assert app.pipeline.index_path("reports", pdf).files_indexed == 1
    record = app.reports.list_reports("reports")["reports"][0]
    result = app.reports.search("reports", "revenue", report_ids=[record["report_id"]])
    assert result["results"]
    assert all(r["source_path"] == str(pdf.resolve()) for r in result["results"])
    def no_embedding(*args, **kwargs):
        raise AssertionError("metadata refresh must not embed")
    monkeypatch.setattr(app.embedding, "embed_documents", no_embedding)
    app.state.clear_reports("reports")
    assert app.pipeline.refresh_reports("reports")["reports_updated"] == 1
    with TestClient(create_web_app(app, settings), base_url="http://127.0.0.1") as client:
        assert client.get("/api/reports?collection=reports").json()["count"] == 1
        selected = client.get("/api/report-search", params={"collection": "reports", "q": "2025 revenue"}).json()
        assert selected["scope"]["action"] == "needs_selection"
        patch = client.patch(f"/api/reports/{record['report_id']}", json={"collection": "reports", "metadata": {"title": "Reviewed"}})
        assert patch.status_code == 200
        assert patch.json()["title"] == "Reviewed"
        denied = client.post("/api/reports/refresh", json={"collection": "reports"}).json()
        assert denied["reports_updated"] == 0
        assert "outside HTTP" in denied["errors"][0]["error"]
        assert client.get("/api/report-search?q=x&limit=oops").status_code == 400
    pdf.write_bytes(pdf.read_bytes() + b"\n")
    changed = app.pipeline.refresh_reports("reports")
    assert changed["reports_updated"] == 0
    assert "changed since indexing" in changed["errors"][0]["error"]
