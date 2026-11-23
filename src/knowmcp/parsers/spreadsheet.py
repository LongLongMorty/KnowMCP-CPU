from __future__ import annotations

import csv
from collections.abc import Iterable, Iterator
from pathlib import Path

from ..logging import get_logger
from ..models import ContentType
from .base import Parser, TextBlock, detect_encoding
from .table_contract import make_table_metadata, render_markdown_table, table_row_range

logger = get_logger(__name__)

XLSX_EXTENSIONS = frozenset({".xlsx", ".xlsm"})
XLS_EXTENSIONS = frozenset({".xls"})
CSV_EXTENSIONS = frozenset({".csv", ".tsv"})
SPREADSHEET_EXTENSIONS = XLSX_EXTENSIONS | XLS_EXTENSIONS | CSV_EXTENSIONS


class SpreadsheetParser(Parser):
    """Excel parser (.xlsx/.xlsm via openpyxl, .xls via xlrd).

    Rows are **streamed** (never materialised as a full list) and emitted one
    block per group of ``rows_per_block`` rows, with the header row repeated at
    the top of every block so column context survives chunking. Emitting stops
    after ``max_blocks`` blocks (0 = unlimited) to bound memory/time on huge
    sheets.
    """

    content_type = ContentType.SPREADSHEET
    extensions = SPREADSHEET_EXTENSIONS

    def __init__(self, rows_per_block: int = 40, max_blocks: int = 0) -> None:
        self._rows_per_block = max(1, rows_per_block)
        self._max_blocks = max(0, max_blocks)

    def parse(self, path: Path) -> list[TextBlock]:
        suffix = path.suffix.lower()
        if suffix in XLSX_EXTENSIONS:
            return self._parse_xlsx(path)
        if suffix in XLS_EXTENSIONS:
            return self._parse_xls(path)
        if suffix in CSV_EXTENSIONS:
            return self._parse_csv(path)
        return []

    def _parse_xlsx(self, path: Path) -> list[TextBlock]:
        try:
            import openpyxl
        except ImportError as exc:  # pragma: no cover
            raise ImportError(
                "Excel support requires 'openpyxl'. Install with: pip install openpyxl"
            ) from exc
        workbook = openpyxl.load_workbook(path, read_only=True, data_only=True)
        try:
            blocks: list[TextBlock] = []
            for sheet in workbook.worksheets:
                rows = (row for row in sheet.iter_rows(values_only=True))
                blocks.extend(
                    self._sheet_blocks(
                        sheet.title,
                        rows,
                        table_source="xlsx",
                        table_id=f"sheet:{sheet.title}",
                    )
                )
                if self._max_blocks and len(blocks) >= self._max_blocks:
                    break
            return blocks
        finally:
            workbook.close()

    def _parse_xls(self, path: Path) -> list[TextBlock]:
        try:
            import xlrd
        except ImportError as exc:  # pragma: no cover
            raise ImportError(
                "Legacy .xls support requires 'xlrd'. Install with: pip install xlrd"
            ) from exc
        book = xlrd.open_workbook(str(path))
        blocks: list[TextBlock] = []
        for sheet in book.sheets():
            rows = (sheet.row_values(r) for r in range(sheet.nrows))
            blocks.extend(
                self._sheet_blocks(
                    sheet.name,
                    rows,
                    table_source="xls",
                    table_id=f"sheet:{sheet.name}",
                )
            )
            if self._max_blocks and len(blocks) >= self._max_blocks:
                break
        return blocks

    def _parse_csv(self, path: Path) -> list[TextBlock]:
        delimiter = "\t" if path.suffix.lower() == ".tsv" else ","
        encoding = detect_encoding(path)
        with path.open("r", encoding=encoding, errors="replace", newline="") as handle:
            reader = csv.reader(handle, delimiter=delimiter)
            return self._sheet_blocks(
                None,
                self._csv_rows(reader),
                table_source="csv",
                table_id="csv:table:0",
            )

    @staticmethod
    def _csv_rows(reader: Iterable[list[str]]) -> Iterator[list[str]]:
        for row in reader:
            if row and row[0].startswith("\ufeff"):
                row[0] = row[0].lstrip("\ufeff")
            yield row

    @staticmethod
    def _cell(value) -> str:
        if value is None:
            return ""
        if isinstance(value, float) and value.is_integer():
            return str(int(value))
        return str(value).strip()

    def _sheet_blocks(
        self,
        name: str | None,
        rows: Iterable,
        *,
        table_source: str,
        table_id: str,
    ) -> list[TextBlock]:
        blocks: list[TextBlock] = []
        header: list[str] | None = None
        buffer: list[list[str]] = []
        start_row = 1
        data_rows = 0
        for raw in rows:
            row = [self._cell(cell) for cell in raw]
            if not any(row):
                continue
            if header is None:
                header = row
                continue
            if not buffer:
                start_row = data_rows + 1
            buffer.append(row)
            data_rows += 1
            if len(buffer) >= self._rows_per_block:
                blocks.append(
                    self._make_block(
                        name, header, buffer, start_row,
                        table_source=table_source, table_id=table_id,
                    )
                )
                buffer = []
                if self._max_blocks and len(blocks) >= self._max_blocks:
                    return blocks
        if header is None:
            return blocks
        if buffer:
            blocks.append(
                self._make_block(
                    name, header, buffer, start_row,
                    table_source=table_source, table_id=table_id,
                )
            )
        elif data_rows == 0:
            blocks.append(
                self._make_block(
                    name, header, [], start_row,
                    table_source=table_source, table_id=table_id,
                )
            )
        return blocks

    @staticmethod
    def _make_block(
        name: str | None,
        header: list[str],
        rows: list[list[str]],
        start_row: int,
        *,
        table_source: str,
        table_id: str,
    ) -> TextBlock:
        text, table_header = render_markdown_table(header, rows)
        columns = len(header)
        for row in rows:
            columns = max(columns, len(row))
        metadata = make_table_metadata(
            table_source=table_source,
            table_id=table_id,
            table_index=0,
            table_header=table_header,
            table_columns=columns,
            table_rows=table_row_range(start=start_row - 1, count=len(rows)),
            start_row=start_row,
            end_row=start_row + len(rows) - 1,
        )
        if name is not None:
            metadata["sheet"] = name
            metadata["table_lead"] = f"[Sheet: {name}]"
        return TextBlock(text=text, metadata=metadata)
