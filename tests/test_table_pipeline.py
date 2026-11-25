from __future__ import annotations

import pytest


def _write_markdown(path) -> None:
    path.write_text(
        "# 财务\n\n"
        "| 项目 | 金额 |\n"
        "|---|---|\n"
        "| 收入 | 100 |\n"
        "| 成本 | 60 |\n",
        encoding="utf-8",
    )


def _write_csv(path) -> None:
    path.write_text("项目,金额\n收入,100\n成本,60\n", encoding="utf-8")


def _write_html(path) -> None:
    path.write_text(
        "<html><head><title>财务</title></head><body>"
        "<h2>经营数据</h2>"
        "<table><tr><th>项目</th><th>金额</th></tr>"
        "<tr><td>收入</td><td>100</td></tr></table>"
        "</body></html>",
        encoding="utf-8",
    )


def _write_docx(path) -> None:
    docx = pytest.importorskip("docx")
    document = docx.Document()
    document.add_heading("财务", level=1)
    table = document.add_table(rows=2, cols=2)
    table.rows[0].cells[0].text = "项目"
    table.rows[0].cells[1].text = "金额"
    table.rows[1].cells[0].text = "收入"
    table.rows[1].cells[1].text = "100"
    document.save(str(path))


def _write_xlsx(path) -> None:
    openpyxl = pytest.importorskip("openpyxl")
    workbook = openpyxl.Workbook()
    sheet = workbook.active
    sheet.title = "库存"
    sheet.append(["项目", "金额"])
    sheet.append(["收入", 100])
    sheet.append(["成本", 60])
    workbook.save(str(path))


def _index(app, collection: str, root):
    stats = app.pipeline.index_path(collection, root)
    assert stats.files_indexed >= 1
    assert not stats.errors
    return stats


def test_markdown_and_csv_tables_reach_facts_and_citation(app, tmp_path):
    root = tmp_path / "corpus"
    root.mkdir()
    _write_markdown(root / "report.md")
    _write_csv(root / "report.csv")

    _index(app, "tables", root)

    facts = app.facts.lookup("tables", "收入", "金额")
    assert len(facts) == 2
    assert {fact["value"] for fact in facts} == {"100"}
    assert {fact["citation"]["table_source"] for fact in facts} == {"markdown", "csv"}
    assert {fact["citation"]["table_id"] for fact in facts} == {
        "markdown:table:0", "csv:table:0"
    }
    assert {fact["table_quality"]["status"] for fact in facts} == {"ok"}
    assert all(fact["review_required"] is False for fact in facts)

    results = app.retrieval.search("tables", "收入", limit=10)
    table_results = [result for result in results if result.metadata.get("kind") == "table"]
    assert table_results
    assert any(
        result.citation["location"].get("table_id") for result in table_results
    )
    assert table_results[0].metadata["table_quality"]["status"] == "ok"
    assert table_results[0].citation["location"]["table_quality"]["status"] == "ok"
    assert table_results[0].quote
    assert "收入" in table_results[0].quote
    assert table_results[0].citation["quote"] == table_results[0].quote

    context = app.store.read_context_by_parent("tables", table_results[0].id)
    assert context


def test_html_table_reaches_facts_and_citation(app, tmp_path):
    pytest.importorskip("bs4")
    pytest.importorskip("markdownify")
    root = tmp_path / "corpus"
    root.mkdir()
    _write_html(root / "page.html")

    _index(app, "tables", root)

    facts = app.facts.lookup("tables", "收入", "金额")
    assert len(facts) == 1
    assert facts[0]["value"] == "100"
    assert facts[0]["citation"]["table_source"] == "html"
    assert facts[0]["citation"]["table_id"] == "html:table:0"

    results = app.retrieval.search("tables", "收入", limit=10)
    table = next(result for result in results if result.metadata.get("kind") == "table")
    assert table.citation["location"]["table_source"] == "html"
    assert table.citation["location"]["table_id"] == "html:table:0"
    assert table.citation["location"]["heading"] == "经营数据"


def test_docx_table_reaches_facts_and_citation(app, tmp_path):
    pytest.importorskip("docx")
    root = tmp_path / "corpus"
    root.mkdir()
    _write_docx(root / "report.docx")

    _index(app, "tables", root)

    facts = app.facts.lookup("tables", "收入", "金额")
    assert len(facts) == 1
    assert facts[0]["value"] == "100"
    assert facts[0]["citation"]["table_source"] == "docx"
    assert facts[0]["citation"]["table_id"] == "docx:table:0"

    results = app.retrieval.search("tables", "收入", limit=10)
    table = next(result for result in results if result.metadata.get("kind") == "table")
    assert table.citation["location"]["table_id"] == "docx:table:0"
    assert table.citation["location"]["heading"] == "财务"


def test_xlsx_table_reaches_facts_and_citation(app, tmp_path):
    pytest.importorskip("openpyxl")
    root = tmp_path / "corpus"
    root.mkdir()
    _write_xlsx(root / "book.xlsx")

    _index(app, "tables", root)

    facts = app.facts.lookup("tables", "收入", "金额")
    assert len(facts) == 1
    assert facts[0]["value"] == "100"
    assert facts[0]["citation"]["table_source"] == "xlsx"
    assert facts[0]["citation"]["table_id"] == "sheet:库存"
    assert facts[0]["citation"]["sheet"] == "库存"

    results = app.retrieval.search("tables", "收入", limit=10)
    table = next(result for result in results if result.metadata.get("kind") == "table")
    assert table.citation["location"]["table_id"] == "sheet:库存"
    assert table.citation["location"]["sheet"] == "库存"
