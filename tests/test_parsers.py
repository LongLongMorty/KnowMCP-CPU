from __future__ import annotations

import pytest

from knowmcp.parsers import ParserRegistry
from knowmcp.parsers.code import CodeParser
from knowmcp.parsers.document import DocumentParser
from knowmcp.parsers.html import HtmlParser
from knowmcp.parsers.markdown import MarkdownParser
from knowmcp.parsers.text import TextParser

PY_SAMPLE = (
    "import os\n"
    "from typing import Any\n\n"
    "class Greeter:\n"
    "    def hello(self, name):\n"
    "        return f'hi {name}'\n\n"
    "    def bye(self):\n"
    "        return 1\n\n"
    "def main():\n"
    "    return Greeter().hello('world')\n"
)

GO_SAMPLE = (
    'package main\n\nimport "fmt"\n\n'
    "type Server struct {\n\tName string\n}\n\n"
    "func (s *Server) Start() {\n\tfmt.Println(s.Name)\n}\n"
)


def test_markdown_breadcrumb(tmp_path):
    path = tmp_path / "doc.md"
    path.write_text("# A\n\ntext a\n\n## B\n\ntext b\n", encoding="utf-8")
    blocks = MarkdownParser().parse(path)
    assert blocks
    breadcrumbs = [block.metadata.get("breadcrumb") for block in blocks]
    assert ["A"] in breadcrumbs
    assert ["A", "B"] in breadcrumbs


def test_markdown_front_matter_stripped(tmp_path):
    path = tmp_path / "doc.md"
    path.write_text("---\ntitle: x\n---\n# Heading\n\nbody\n", encoding="utf-8")
    blocks = MarkdownParser().parse(path)
    assert all("title: x" not in block.text for block in blocks)


def test_code_parser_python_structure(tmp_path):
    pytest.importorskip("tree_sitter_python")
    path = tmp_path / "sample.py"
    path.write_text(PY_SAMPLE, encoding="utf-8")
    blocks = CodeParser().parse(path)
    kinds = {block.metadata.get("kind") for block in blocks}
    symbols = {block.metadata.get("symbol") for block in blocks}
    assert "file_context" in kinds
    assert "class" in kinds
    assert "function" in kinds
    assert "Greeter.hello" in symbols
    assert "main" in symbols


def test_code_parser_go_receiver(tmp_path):
    pytest.importorskip("tree_sitter_go")
    path = tmp_path / "m.go"
    path.write_text(GO_SAMPLE, encoding="utf-8")
    blocks = CodeParser().parse(path)
    symbols = {block.metadata.get("symbol") for block in blocks}
    assert "Server.Start" in symbols


def test_code_parser_falls_back_without_grammar(tmp_path, monkeypatch):
    path = tmp_path / "sample.py"
    path.write_text(PY_SAMPLE, encoding="utf-8")
    parser = CodeParser()
    monkeypatch.setattr(parser, "_build_parser", staticmethod(lambda config: None))
    blocks = parser.parse(path)
    assert len(blocks) == 1
    assert blocks[0].metadata["kind"] == "file"


def test_html_parser(tmp_path):
    pytest.importorskip("bs4")
    path = tmp_path / "page.html"
    path.write_text(
        "<html><head><title>Guide</title></head><body>"
        "<script>var x=1</script>"
        "<h1>Intro</h1><p>Hello world.</p>"
        "<h2>Details</h2><p>More text here.</p>"
        "</body></html>",
        encoding="utf-8",
    )
    blocks = HtmlParser().parse(path)
    assert blocks
    breadcrumbs = [block.metadata.get("breadcrumb") for block in blocks]
    assert ["Intro"] in breadcrumbs
    assert ["Intro", "Details"] in breadcrumbs
    assert all("var x" not in block.text for block in blocks)
    assert blocks[0].metadata.get("title") == "Guide"


def test_html_parser_preserves_table_via_markdown(tmp_path):
    pytest.importorskip("markdownify")
    path = tmp_path / "t.html"
    path.write_text(
        "<html><body><h1>Stock</h1>"
        "<table><tr><th>name</th><th>qty</th></tr>"
        "<tr><td>apple</td><td>3</td></tr></table></body></html>",
        encoding="utf-8",
    )
    blocks = HtmlParser().parse(path)
    joined = "\n".join(block.text for block in blocks)
    assert "# Stock" in joined
    assert "| name | qty |" in joined  # table structure preserved
    assert blocks[0].metadata.get("kind") == "web"


def test_html_parser_plain_text_fallback(tmp_path):
    path = tmp_path / "t.html"
    path.write_text(
        "<html><body><h1>Stock</h1>"
        "<table><tr><th>name</th></tr><tr><td>apple</td></tr></table></body></html>",
        encoding="utf-8",
    )
    blocks = HtmlParser(html_to_markdown=False).parse(path)
    joined = "\n".join(block.text for block in blocks)
    assert "| name |" not in joined  # DOM text extraction, not markdown


def test_docx_parser(tmp_path):
    docx = pytest.importorskip("docx")
    path = tmp_path / "doc.docx"
    document = docx.Document()
    document.add_heading("Overview", level=1)
    document.add_paragraph("KnowMCP indexes local documents.")
    table = document.add_table(rows=1, cols=2)
    table.rows[0].cells[0].text = "key"
    table.rows[0].cells[1].text = "value"
    document.save(str(path))

    blocks = DocumentParser().parse(path)
    text = "\n".join(block.text for block in blocks)
    assert "KnowMCP indexes local documents." in text
    assert "key | value" in text
    assert any(block.metadata.get("kind") == "table" for block in blocks)


def test_pdf_parser(tmp_path):
    pymupdf = pytest.importorskip("pymupdf")
    path = tmp_path / "doc.pdf"
    document = pymupdf.open()
    page = document.new_page()
    page.insert_text((72, 72), "KnowMCP PDF content")
    document.save(str(path))
    document.close()

    blocks = DocumentParser().parse(path)
    assert blocks
    assert any("KnowMCP PDF content" in block.text for block in blocks)
    assert blocks[0].metadata.get("kind") == "page"


def test_text_parser_streams_lines(tmp_path):
    path = tmp_path / "a.txt"
    path.write_text("line one\n\nline two\n", encoding="utf-8")
    blocks = TextParser().parse(path)
    assert [block.text for block in blocks] == ["line one", "line two"]


def test_text_parser_handles_gb18030_csv(tmp_path):
    path = tmp_path / "gb.csv"
    path.write_bytes("名称,数量\n苹果,3\n".encode("gb18030"))
    blocks = TextParser().parse(path)
    assert "苹果,3" in "\n".join(block.text for block in blocks)


def test_registry_routes_extensions(tmp_path):
    registry = ParserRegistry()
    assert registry.parser_for(tmp_path / "a.md").content_type.value == "markdown"
    assert registry.parser_for(tmp_path / "a.py").content_type.value == "code"
    assert registry.parser_for(tmp_path / "a.html").content_type.value == "web"
    assert registry.parser_for(tmp_path / "a.pdf").content_type.value == "document"
    assert registry.parser_for(tmp_path / "a.pptx").content_type.value == "document"
    assert registry.parser_for(tmp_path / "a.png").content_type.value == "image"
    assert registry.parser_for(tmp_path / "a.unknownext").content_type.value == "text"
    assert registry.is_binary(tmp_path / "clip.mp4")
    assert not registry.is_binary(tmp_path / "report.pdf")
    assert not registry.is_binary(tmp_path / "slides.pptx")
    assert not registry.is_binary(tmp_path / "photo.png")
