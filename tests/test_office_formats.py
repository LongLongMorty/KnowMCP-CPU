from __future__ import annotations

from pathlib import Path

import pytest

from knowmcp.models import ContentType
from knowmcp.parsers import ParserRegistry
from knowmcp.parsers.office_legacy import LegacyOfficeParser
from knowmcp.parsers.spreadsheet import SpreadsheetParser


def _write_xlsx(path: Path) -> None:
    openpyxl = pytest.importorskip("openpyxl")
    workbook = openpyxl.Workbook()
    sheet = workbook.active
    sheet.title = "库存"
    sheet.append(["名称", "数量"])
    sheet.append(["苹果", 3])
    sheet.append(["香蕉", 5])
    workbook.save(str(path))


def _write_xls(path: Path) -> None:
    xlwt = pytest.importorskip("xlwt")
    workbook = xlwt.Workbook()
    sheet = workbook.add_sheet("库存")
    sheet.write(0, 0, "名称")
    sheet.write(0, 1, "数量")
    sheet.write(1, 0, "苹果")
    sheet.write(1, 1, 3)
    workbook.save(str(path))


def test_xlsx_parser_repeats_header(tmp_path):
    path = tmp_path / "data.xlsx"
    _write_xlsx(path)
    parser = SpreadsheetParser(rows_per_block=1)
    blocks = parser.parse(path)
    assert len(blocks) == 2  # two data rows, rows_per_block=1
    for block in blocks:
        assert block.metadata["kind"] == "table"
        assert block.metadata["table_source"] == "xlsx"
        assert block.metadata["table_id"] == "sheet:库存"
        assert block.metadata["sheet"] == "库存"
        assert block.metadata["table_header"] == "| 名称 | 数量 |\n|---|---|"
        assert block.text.startswith(block.metadata["table_header"])
        assert "名称 | 数量" in block.text  # header repeated in every block
    assert blocks[0].metadata["table_rows"] == [0, 1]
    assert blocks[1].metadata["table_rows"] == [1, 2]
    joined = "\n".join(block.text for block in blocks)
    assert "苹果 | 3" in joined
    assert "香蕉 | 5" in joined


def test_xlsx_max_blocks_stops_early(tmp_path):
    path = tmp_path / "data.xlsx"
    _write_xlsx(path)  # header + 2 data rows
    blocks = SpreadsheetParser(rows_per_block=1, max_blocks=1).parse(path)
    assert len(blocks) == 1


def test_xlsx_content_type():
    assert SpreadsheetParser().content_type is ContentType.SPREADSHEET


def test_xls_parser(tmp_path):
    path = tmp_path / "old.xls"
    _write_xls(path)
    blocks = SpreadsheetParser().parse(path)
    text = "\n".join(block.text for block in blocks)
    assert "名称 | 数量" in text
    assert "苹果 | 3" in text


def test_csv_parser_quotes_and_blank_rows(tmp_path):
    path = tmp_path / "data.csv"
    path.write_text('名称,备注\n"苹果,红",3\n\n香蕉,5\n', encoding="utf-8")
    blocks = SpreadsheetParser(rows_per_block=1).parse(path)
    assert len(blocks) == 2
    for block in blocks:
        assert block.metadata["kind"] == "table"
        assert block.metadata["table_source"] == "csv"
        assert block.metadata["table_id"] == "csv:table:0"
        assert block.metadata["table_header"] == "| 名称 | 备注 |\n|---|---|"
        assert block.text.startswith(block.metadata["table_header"])
    assert "| 苹果,红 | 3 |" in blocks[0].text
    assert blocks[0].metadata["table_rows"] == [0, 1]
    assert blocks[1].metadata["table_rows"] == [1, 2]


def test_tsv_parser_uses_tab_delimiter(tmp_path):
    path = tmp_path / "data.tsv"
    path.write_text("名称\t数量\n苹果\t3\n", encoding="utf-8")
    [block] = SpreadsheetParser().parse(path)
    assert block.metadata["table_source"] == "csv"
    assert "| 苹果 | 3 |" in block.text


def test_csv_max_blocks_stops_early(tmp_path):
    path = tmp_path / "data.csv"
    path.write_text("名称,数量\n苹果,3\n香蕉,5\n", encoding="utf-8")
    blocks = SpreadsheetParser(rows_per_block=1, max_blocks=1).parse(path)
    assert len(blocks) == 1


def test_registry_routes_new_office_formats(tmp_path):
    registry = ParserRegistry()
    assert registry.parser_for(tmp_path / "a.xlsx").content_type is ContentType.SPREADSHEET
    assert registry.parser_for(tmp_path / "a.xls").content_type is ContentType.SPREADSHEET
    assert registry.parser_for(tmp_path / "a.csv").content_type is ContentType.SPREADSHEET
    assert registry.parser_for(tmp_path / "a.tsv").content_type is ContentType.SPREADSHEET
    assert registry.parser_for(tmp_path / "a.doc").content_type is ContentType.DOCUMENT
    assert registry.parser_for(tmp_path / "a.ppt").content_type is ContentType.DOCUMENT
    assert not registry.is_binary(tmp_path / "a.xlsx")
    assert not registry.is_binary(tmp_path / "a.doc")
    assert not registry.is_binary(tmp_path / "a.ppt")


def test_legacy_parser_without_soffice_raises(tmp_path):
    doc = tmp_path / "old.doc"
    doc.write_bytes(b"\xd0\xcf\x11\xe0")  # OLE header, not really parsed
    parser = LegacyOfficeParser(soffice="Z:/definitely/missing/soffice.exe")
    with pytest.raises(RuntimeError):
        parser.parse(doc)


def test_legacy_parser_disabled_raises(tmp_path):
    doc = tmp_path / "old.doc"
    doc.write_bytes(b"\xd0\xcf\x11\xe0")
    parser = LegacyOfficeParser(enabled=False)
    with pytest.raises(RuntimeError):
        parser.parse(doc)
