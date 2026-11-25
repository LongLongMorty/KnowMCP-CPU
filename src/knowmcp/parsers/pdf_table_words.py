"""Native-PDF tables rebuilt from word coordinates (no table detection).

Rows come from clustering PyMuPDF word boxes on their vertical centre; this was
measured at 30/30 same-row coverage on Lenovo annual reports where
``find_tables().extract()`` reached 21/30 (docs/report-table-b0-words-2026-10-19.md).

Everything here is geometry plus a generic "does this cell look like a number"
test, so it applies to any native PDF, not to a particular report layout:

1. ``cluster_rows``: words -> rows (vertical centre within ``y_tol``).
2. ``split_cells``: within a row, words closer than ``cell_gap`` form one cell.
3. ``find_regions``: runs of rows with >= 2 cells and a numeric cell.
4. ``column_bounds``: vertical whitespace channels of a region's cell spans.
5. ``header_row_count``: leading region rows without amount-like cells.
6. ``render_markdown``: cells mapped to columns -> Markdown table.

Group rows (``row_groups`` / ``trailing_group``) are the exception: they are
heuristics tuned on Chinese financial statements (pilot files 006-008.pdf).

Known limitations
-----------------
Group rows:

- Only Chinese section numbering ("一." / "二、" / "（一）") marks a group row
  inside the body.  Arabic numbering ("1．期初余额") is treated as an ordinary
  row, because in these reports such rows carry values.
- Un-numbered group rows are recognised only in the group-column layout
  (data rows keep column 0 empty, labels in column 1), e.g. "应收账款" over
  per-company rows.  An un-numbered title above an ordinary table is ignored.
- One group level only: a nested "（一）" under "一." replaces it, it does not
  build "一/（一）".
- Cross-page carry: only a title the previous page ends with (after a
  multi-cell header row, before any data row, footer "第 N 页" skipped), and
  only into the first table within ``_PAGE_TOP_ROWS`` rows of the next page.
  Footers in other languages are not recognised.

Tables:

- Multi-row column headers are flattened per column (``_header_labels``); when
  spanning cells do not line up with the data columns their words can land in
  the wrong columns (e.g. 008.pdf "关联租赁情况").
- Text-only tables are not detected: ``find_regions`` needs a numeric cell
  in each data row.  E.g. 001.pdf "表1 国内外智能体开发工具与平台"
  (公司名称 | 工具名称 | 国别 | 功能, all text) yields no table and no facts;
  questions such as "属于美国的产品有多少个" also need counting rows, which
  facts lookup does not do.
- Section titles and table names ("固定资产情况表") are not part of any table.
- Scanned / OCR'd pages and garbled text layers are skipped by the caller.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

_NUMBER = re.compile(r"^[(（]?[-+−]?\d[\d,，]*(?:\.\d+)?[)）]?%?$")
_YEAR = re.compile(r"^(?:19|20)\d{2}(?:年(?:度)?)?$")
# Section numbering of a group row inside a table ("二. 累计折旧", "（一）...").
# Arabic numbering ("1．期初余额") is left out: those rows carry values.
_GROUP_PREFIX = re.compile(r"^(?:[一二三四五六七八九十]+\s*[.、．]|[(（][一二三四五六七八九十]+[)）])\s*")
# A table continued from the previous page starts within this many rows of the
# page top (running header lines + repeated column header).
_PAGE_TOP_ROWS = 8
# Page footer such as "财务报表附注 第54页".
_FOOTER = re.compile(r"第\s*\d+\s*页")


@dataclass(slots=True)
class Cell:
    x0: float
    x1: float
    text: str


@dataclass(slots=True)
class WordRow:
    y_center: float
    words: list[tuple[float, float, str]] = field(default_factory=list)  # (x0, x1, text)
    cells: list[Cell] = field(default_factory=list)


def cluster_rows(words, y_tol: float = 3.0) -> list[WordRow]:
    """Cluster ``page.get_text("words")`` tuples into rows by vertical centre."""
    ordered = sorted(words, key=lambda w: (w[1] + w[3]) / 2)
    rows: list[WordRow] = []
    for x0, y0, x1, y1, text, *_ in ordered:
        if not str(text).strip():
            continue
        yc = (y0 + y1) / 2
        if rows and yc - rows[-1].y_center <= y_tol:
            row = rows[-1]
            n = len(row.words)
            row.y_center = (row.y_center * n + yc) / (n + 1)
            row.words.append((x0, x1, text))
        else:
            rows.append(WordRow(y_center=yc, words=[(x0, x1, text)]))
    for row in rows:
        row.words.sort(key=lambda w: w[0])
    return rows


def raw_lines(words, bbox=None, *, y_tol: float = 3.0) -> list[str]:
    """Words inside ``bbox`` as reading-order lines, without cell assignment.

    This is the independent view used to verify a reconstructed table: the
    parser assigns words to cells, this only groups them by visual line.  The
    same source words therefore expose a bad column/row assignment.
    """
    if bbox is not None:
        x0, y0, x1, y1 = bbox
        selected = [
            word
            for word in words
            if x0 <= (word[0] + word[2]) / 2 <= x1
            and y0 <= (word[1] + word[3]) / 2 <= y1
        ]
    else:
        selected = list(words)
    lines = []
    for row in cluster_rows(selected, y_tol=y_tol):
        text = " ".join(word[2] for word in row.words).strip()
        if text:
            lines.append(text)
    return lines


def merge_wrapped(rows: list[WordRow], max_gap: float) -> list[WordRow]:
    """Merge physical rows closer than ``max_gap`` into one logical row.

    A cell whose text wraps puts its lines above and below the (vertically
    centred) values of the same row, much closer together than the normal row
    pitch.  Words keep their top-to-bottom order within a column.

    Two rows that both hold an amount are never merged: tightly spaced
    financial tables have a row pitch close to one word height, and treating
    those rows as wrapped text concatenated whole statements into single cells
    (077/060/063).  A wrapped fragment or a header line has no amount, so it
    still merges.
    """
    merged: list[WordRow] = []
    prev_y = None
    for row in rows:
        if (
            merged
            and prev_y is not None
            and row.y_center - prev_y < max_gap
            and not (_row_has_amount(merged[-1]) and _row_has_amount(row))
        ):
            target = merged[-1]
            target.words = sorted([*target.words, *row.words], key=lambda w: w[0])
        else:
            merged.append(WordRow(y_center=row.y_center, words=list(row.words)))
        prev_y = row.y_center
    return merged


def split_cells(row: WordRow, cell_gap: float) -> list[Cell]:
    """Merge horizontally adjacent words into cells; a wide gap starts a new cell."""
    cells: list[Cell] = []
    for x0, x1, text in row.words:
        if cells and x0 - cells[-1].x1 < cell_gap:
            last = cells[-1]
            # Wrapped text stacked within a cell: join without space if both
            # sides are CJK and this word left-aligns with the cell (x0 delta
            # small relative to cell width).
            sep = " "
            if (abs(x0 - last.x0) < cell_gap / 3
                and last.text and text
                and ord(last.text[-1]) >= 0x2E80 and ord(text[0]) >= 0x2E80):
                sep = ""
            last.x1 = max(last.x1, x1)
            last.text = f"{last.text}{sep}{text}"
        else:
            cells.append(Cell(x0, x1, text))
    row.cells = cells
    return cells


def is_amount(text: str) -> bool:
    """Numeric value cell (amount, ratio, count); a bare year is not an amount."""
    token = text.replace(" ", "")
    return bool(_NUMBER.match(token)) and not _YEAR.match(token)


def _row_has_amount(row: WordRow) -> bool:
    return any(is_amount(word[2]) for word in row.words)


def _is_table_row(row: WordRow) -> bool:
    return len(row.cells) >= 2 and any(is_amount(c.text) for c in row.cells)


@dataclass(slots=True)
class PdfTable:
    header: list[str]  # one flattened label per column ("" when unknown)
    rows: list[list[str]]
    header_rows: int  # source rows folded into ``header``
    # Per row: title of the group row above it ("二. 累计折旧" -> "累计折旧"),
    # "" when none.  Empty list when the table has no group rows.
    row_groups: list[str] = field(default_factory=list)
    # Bounding box (x0, y0, x1, y1) of the table region in page coordinates.
    # Set by extract_tables when word-level coordinates are available.
    bbox: tuple[float, float, float, float] | None = None
    # Prose directly above the table (title, group row, unit), set by the
    # parser when ``pdf_table_lead_chars`` > 0.
    lead: str = ""

    @property
    def n_cols(self) -> int:
        return len(self.header)

    def quality_signals(self) -> dict[str, float]:
        """Fractions used by ``table_quality.quality_from_pdf_signals``.

        The values describe how well the word-coordinate reconstruction held
        together, not whether the numbers in the source are correct.
        """
        n_cols = self.n_cols
        rows = self.rows
        header_coverage = (
            sum(1 for label in self.header if label) / n_cols if n_cols else 0.0
        )
        row_consistency = (
            sum(1 for row in rows if len(row) == n_cols) / len(rows) if rows else 0.0
        )
        total = len(rows) * n_cols
        filled = sum(1 for row in rows for value in row if value)
        fill_rate = filled / total if total else 0.0
        labelled = sum(1 for row in rows if any(v and not is_amount(v) for v in row))
        label_coverage = labelled / len(rows) if rows else 0.0
        filled_headers = [h for h in self.header if h]
        return {
            "header_coverage": header_coverage,
            "row_consistency": row_consistency,
            "fill_rate": fill_rate,
            "label_coverage": label_coverage,
            "header_max_chars": max((len(h) for h in self.header), default=0),
            "header_unique": len(filled_headers) == len(set(filled_headers)),
            "max_cell_chars": max(
                (len(value) for row in rows for value in row), default=0
            ),
            "n_rows": len(rows),
        }

    def cells(self):
        """Yield ``(row_idx, col_idx, row_label, col_label, value)`` per value cell.

        See :func:`table_cells`.
        """
        return table_cells(self.header, self.rows)

    def header_markdown(self) -> str:
        head = "| " + " | ".join(self.header) + " |"
        return head + "\n|" + "---|" * self.n_cols

    def to_markdown(self) -> str:
        body = ["| " + " | ".join(r) + " |" for r in self.rows]
        return "\n".join([self.header_markdown(), *body])


def table_cells(header: list[str], rows: list[list[str]]):
    """Yield ``(row_idx, col_idx, row_label, col_label, value)`` per value cell.

    The row label is the leftmost non-empty, non-amount cell (a label column
    may be empty on total rows, with the label shifted right).  The label cell
    itself and empty cells are not yielded.
    """
    for row_idx, row in enumerate(rows):
        label_col = next((i for i, v in enumerate(row) if v and not is_amount(v)), None)
        row_label = row[label_col] if label_col is not None else ""
        for col_idx, value in enumerate(row):
            if not value or col_idx == label_col:
                continue
            col_label = header[col_idx] if col_idx < len(header) else ""
            yield (row_idx, col_idx, row_label, col_label, value)


_UNESCAPED_PIPE = re.compile(r"(?<!\\)\|")


def split_markdown_row(line: str) -> list[str]:
    """Cells of one ``| a | b |`` Markdown row (``\\|`` stays a literal pipe)."""
    parts = _UNESCAPED_PIPE.split(line.strip())
    return [p.strip().replace(r"\|", "|") for p in parts[1:-1]]


def parse_markdown_table(text: str) -> tuple[list[str], list[list[str]]] | None:
    """``(header, rows)`` of a Markdown table; non-``|`` lines (context) are skipped."""
    lines = [ln for ln in text.split("\n") if ln.strip().startswith("|")]
    if len(lines) < 3:  # header + separator + at least one row
        return None
    return split_markdown_row(lines[0]), [split_markdown_row(ln) for ln in lines[2:]]


def markdown_table_labels(text: str) -> tuple[list[str], list[str]]:
    """Distinct row and column labels of the value cells, in table order."""
    parsed = parse_markdown_table(text)
    if parsed is None:
        return [], []
    rows: dict[str, None] = {}
    cols: dict[str, None] = {}
    for _, _, row_label, col_label, _ in table_cells(*parsed):
        if row_label:
            rows[row_label] = None
        if col_label:
            cols[col_label] = None
    return list(rows), list(cols)


def find_regions(rows: list[WordRow], *, max_header_rows: int = 3, min_rows: int = 3,
                 max_row_gap: float = 3.0) -> list[tuple[int, int, int]]:
    """Return ``(start, header_end, end)`` for runs of table rows.

    A run is consecutive rows holding >= 2 cells and an amount, with no vertical
    jump above ``max_row_gap`` times the median row pitch.  Up to
    ``max_header_rows`` multi-cell rows directly above it become header rows.
    """
    if len(rows) < min_rows:
        return []
    pitches = sorted(b.y_center - a.y_center for a, b in zip(rows, rows[1:], strict=False))
    limit = max_row_gap * pitches[len(pitches) // 2] if pitches else 0.0

    def near(i: int) -> bool:  # row i follows row i-1 closely
        return rows[i].y_center - rows[i - 1].y_center <= limit

    regions: list[tuple[int, int, int]] = []
    i = 0
    while i < len(rows):
        if not _is_table_row(rows[i]):
            i += 1
            continue
        # Left edge of the value columns: label-only rows stay left of it.
        value_left = _amount_left(rows[i])
        end = i + 1
        while end < len(rows) and near(end):
            if _is_table_row(rows[end]):
                value_left = min(value_left, _amount_left(rows[end]))
                end += 1
                continue
            # Row labels without values (empty rows, section titles, wrapped
            # label lines) belong to the table only if a data row follows.
            j = end
            while (j < len(rows) and near(j) and not _is_table_row(rows[j])
                   and _is_label_only(rows[j], value_left)):
                j += 1
            if j < len(rows) and j > end and near(j) and _is_table_row(rows[j]):
                end = j
            else:
                break

        # Expand upward to capture header rows
        start = i
        floor = regions[-1][2] if regions else 0
        label_right = rows[i].cells[0].x1  # right edge of the label column
        while (start > floor and i - start < max_header_rows and near(start)
               and _is_header_row(rows[start - 1], label_right)):
            start -= 1

        # Accept region if: (a) enough data rows, or (b) has header + at least 1 data row
        data_rows = end - i
        has_header = start < i
        if data_rows >= min_rows or (has_header and data_rows >= 1):
            regions.append((start, i, end))

        i = end
    return regions


def _amount_left(row: WordRow) -> float:
    return min(c.x0 for c in row.cells if is_amount(c.text))


def _is_label_only(row: WordRow, value_left: float) -> bool:
    """Every cell ends left of the value columns (a row label with no values)."""
    return bool(row.cells) and all(c.x1 <= value_left for c in row.cells)


def _is_header_row(row: WordRow, label_right: float) -> bool:
    """Multi-cell row, or a single spanning cell over the value columns only.

    The second case is the upper level of a multi-level header (e.g. a year over
    two sub-columns); titles and unit lines start in the label column instead.
    """
    if len(row.cells) >= 2:
        return True
    return len(row.cells) == 1 and row.cells[0].x0 > label_right


def column_bounds(rows: list[WordRow], min_channel: float = 4.0) -> list[float]:
    """Separators between columns: x channels no data cell crosses.

    Spans from rows that land in at most 10% of rows may cross a channel, so a
    single misaligned cell does not merge two columns.
    """
    spans = [(c.x0, c.x1) for r in rows for c in r.cells]
    if not spans:
        return []
    left = int(min(s[0] for s in spans))
    right = int(max(s[1] for s in spans)) + 1
    cover = [0] * (right - left + 1)
    for x0, x1 in spans:
        for x in range(int(x0) - left, int(x1) - left + 1):
            cover[x] += 1
    allowed = len(rows) // 10
    bounds: list[float] = []
    run_start = None
    for x, count in enumerate(cover):
        if count <= allowed:
            if run_start is None:
                run_start = x
        elif run_start is not None:
            if x - run_start >= min_channel and run_start > 0:
                bounds.append(left + (run_start + x) / 2)
            run_start = None
    return bounds


def _column_of(x: float, bounds: list[float]) -> int:
    for index, bound in enumerate(bounds):
        if x < bound:
            return index
    return len(bounds)


def _assign(row: WordRow, bounds: list[float]) -> list[str]:
    """Place each cell in the column holding its centre."""
    out = [""] * (len(bounds) + 1)
    for cell in row.cells:
        col = _column_of((cell.x0 + cell.x1) / 2, bounds)
        out[col] = f"{out[col]} {cell.text}".strip()
    return out


def _header_labels(rows: list[WordRow], bounds: list[float]) -> list[str]:
    """Flatten multi-level header rows into one label per column.

    A header cell spanning several columns (e.g. a year over two sub-columns)
    is repeated on every column it overlaps, so each column keeps its full path.
    """
    n = len(bounds) + 1
    edges = [float("-inf"), *bounds, float("inf")]
    labels: list[list[str]] = [[] for _ in range(n)]
    for row in rows:
        for cell in row.cells:
            cols = [c for c in range(n) if cell.x0 < edges[c + 1] and cell.x1 > edges[c]]
            if not cols:
                cols = [_column_of((cell.x0 + cell.x1) / 2, bounds)]
            for col in cols:
                if cell.text not in labels[col]:
                    labels[col].append(cell.text)
    return [" ".join(parts) for parts in labels]


def _escape(text: str) -> str:
    return text.replace("|", r"\|")


def trailing_group(words, *, y_tol: float = 3.0, cell_gap: float | None = None) -> str:
    """Last group title left dangling at the bottom of this page (e.g. "一. 账面原值").

    Returned only when the last few rows (skipping footer rows) are a multi-cell
    header row followed by a numbered group title with <= 2 short continuation
    rows, no data rows beneath it.  Otherwise "".
    """
    if not words:
        return ""
    if cell_gap is None:
        heights = sorted(w[3] - w[1] for w in words)
        cell_gap = max(heights[len(heights) // 2], 1.0)
    rows = merge_wrapped(cluster_rows(words, y_tol=y_tol), max_gap=cell_gap)
    for row in rows:
        split_cells(row, cell_gap)
    # Scan upward from the bottom, skipping footer rows.
    i = len(rows) - 1
    while i >= 0 and any(_FOOTER.search(c.text) for c in rows[i].cells):
        i -= 1
    if i < 1:  # Need at least one header row + one group row
        return ""
    # Last row(s) must be single-cell label(s) without values, the first one
    # matching the group prefix, the rest continuation rows (short, CJK).
    label_rows = []
    while i >= 0 and len(rows[i].cells) == 1 and not is_amount(rows[i].cells[0].text):
        label_rows.insert(0, rows[i])
        i -= 1
    if not label_rows or not _GROUP_PREFIX.match(label_rows[0].cells[0].text):
        return ""
    # Continuation rows: short (≤4 chars), CJK, no prefix, aligned x0.
    first = label_rows[0]
    x0 = first.cells[0].x0
    for row in label_rows[1:]:
        text = row.cells[0].text
        if (len(text) > 4 or abs(row.cells[0].x0 - x0) > cell_gap
                or not text or ord(text[0]) < 0x2E80 or _GROUP_PREFIX.match(text)):
            return ""  # Not a continuation
    # Row above the label is a multi-cell header row (e.g. "项目 房屋及建筑物 ...").
    if i < 0 or len(rows[i].cells) < 2:
        return ""
    title = _GROUP_PREFIX.sub("", "".join(r.cells[0].text for r in label_rows))
    return _escape(title)


def extract_tables(words, *, y_tol: float = 3.0, cell_gap: float | None = None,
                   max_cols: int = 30, carry_group: str = "") -> list[PdfTable]:
    """Rebuild tables from ``page.get_text("words")`` tuples.

    ``cell_gap`` defaults to one median word height: a normal space is well
    below it, a column gutter well above.  ``carry_group`` is a group title
    left dangling at the bottom of the previous page (see
    :func:`trailing_group`); it applies to a table starting near the page top.
    """
    if not words:
        return []
    if cell_gap is None:
        heights = sorted(w[3] - w[1] for w in words)
        cell_gap = max(heights[len(heights) // 2], 1.0)
    rows = merge_wrapped(cluster_rows(words, y_tol=y_tol), max_gap=cell_gap)
    for row in rows:
        split_cells(row, cell_gap)
    tables: list[PdfTable] = []
    regions = find_regions(rows)
    for n, (start, header_end, end) in enumerate(regions):
        data = rows[header_end:end]
        bounds = column_bounds(data)
        if not bounds or len(bounds) + 1 > max_cols:
            continue
        header = [_escape(t) for t in _header_labels(rows[start:header_end], bounds)]
        body = [[_escape(t) for t in _assign(r, bounds)] for r in data]
        # A group title right above the region (left of the label column, so
        # find_regions did not take it as a header row).
        floor = regions[n - 1][2] if n else 0
        above = rows[start - 1] if start > floor else None
        lead = _lead_group(above, rows[start], bounds, body, _median_pitch(data))
        if not lead and n == 0 and start <= _PAGE_TOP_ROWS:
            lead = carry_group
        region_rows = rows[start:end]
        # Bbox from cells' x-span + rows' y_center range ± cell_gap margin.
        all_cells = [c for r in region_rows for c in r.cells]
        if all_cells:
            rx0 = min(c.x0 for c in all_cells)
            rx1 = max(c.x1 for c in all_cells)
            ry0 = region_rows[0].y_center - cell_gap
            ry1 = region_rows[-1].y_center + cell_gap
            table_bbox: tuple[float, float, float, float] | None = (rx0, ry0, rx1, ry1)
        else:
            table_bbox = None
        tables.append(PdfTable(header=header, rows=body, header_rows=header_end - start,
                               row_groups=row_groups(body, lead), bbox=table_bbox))
    return tables


def _group_title(row: list[str], label_only_col0: bool) -> str | None:
    """Group title of a value-less row, or None when it is an ordinary row.

    A group row is a single label in column 0 that either carries Chinese
    section numbering ("二. 累计") or sits in a table whose data rows keep
    column 0 empty (labels one column right, the group column on the left).
    """
    filled = [i for i, v in enumerate(row) if v]
    if filled != [0] or is_amount(row[0]):
        return None
    if _GROUP_PREFIX.match(row[0]):
        return _GROUP_PREFIX.sub("", row[0])
    return row[0] if label_only_col0 else None


def _group_column_layout(body: list[list[str]]) -> bool:
    """Data rows keep column 0 empty and their label in column 1."""
    data = [r for r in body if any(is_amount(v) for v in r)]
    return bool(data) and all(len(r) > 1 and not r[0] and r[1] and not is_amount(r[1])
                              for r in data)


def _median_pitch(rows: list[WordRow]) -> float:
    pitches = sorted(b.y_center - a.y_center for a, b in zip(rows, rows[1:], strict=False))
    return pitches[len(pitches) // 2] if pitches else 0.0


def _lead_group(above: WordRow | None, first: WordRow, bounds: list[float],
                body: list[list[str]], pitch: float, max_row_gap: float = 3.0) -> str:
    """Group title on the row right above the table (e.g. "应收账款").

    Only in the group-column layout, only a single cell that lands in column 0,
    and no farther above the first table row than ``max_row_gap`` times the
    data rows' median pitch (the same tolerance as :func:`find_regions`).
    """
    if above is None or len(above.cells) != 1 or not _group_column_layout(body):
        return ""
    cell = above.cells[0]
    if _column_of((cell.x0 + cell.x1) / 2, bounds) != 0 or is_amount(cell.text):
        return ""
    if pitch <= 0 or first.y_center - above.y_center > max_row_gap * pitch:
        return ""
    return _escape(cell.text)


def row_groups(body: list[list[str]], lead: str = "") -> list[str]:
    """Group title in effect for each row ("" outside any group).

    Value-less continuation rows right after a numbered title ("二. 累计" then
    "折旧") are part of the title.  Returns [] when the table has no groups.
    """
    col0_groups = _group_column_layout(body)
    groups: list[str] = []
    current = lead
    extending = False
    for row in body:
        title = _group_title(row, col0_groups)
        if title is not None:
            current = title
            extending = bool(_GROUP_PREFIX.match(row[0]))
        elif (extending and [i for i, v in enumerate(row) if v] == [0]
              and not any(is_amount(v) for v in row)):
            current += row[0]
        else:
            extending = False
        groups.append(current)
    return groups if any(groups) else []


def text_outside(words, bboxes) -> str:
    """Page text from ``get_text("words")`` with words inside any bbox removed.

    A word is inside a bbox when its centre is.  Lines and blocks keep the
    PyMuPDF reading order; words of one line are joined by a space (the
    words API splits on whitespace, so a space stood there).
    """
    boxes = [b for b in bboxes if b is not None]
    lines: dict[tuple[int, int], list[str]] = {}
    for x0, y0, x1, y1, text, block_no, line_no, *_ in words:
        cx, cy = (x0 + x1) / 2, (y0 + y1) / 2
        if any(bx0 <= cx <= bx1 and by0 <= cy <= by1 for bx0, by0, bx1, by1 in boxes):
            continue
        lines.setdefault((block_no, line_no), []).append(text)
    return "\n".join(" ".join(parts) for _, parts in sorted(lines.items()))


def text_above_bbox(words, bbox: tuple[float, float, float, float],
                    max_chars: int, all_bboxes) -> str:
    """Prose between ``bbox`` and the nearest table above it, last ``max_chars``.

    Words inside any table bbox are skipped.  A word counts as above when its
    bottom edge is at or above the table top and its top edge is at or below
    the bottom of the closest table higher on the page (page top if none).
    """
    top = bbox[1]
    boxes = [b for b in all_bboxes if b is not None]
    floor = max((b[3] for b in boxes if b[3] <= top), default=float("-inf"))
    lines: dict[tuple[int, int], list[str]] = {}
    for x0, y0, x1, y1, text, block_no, line_no, *_ in words:
        cx, cy = (x0 + x1) / 2, (y0 + y1) / 2
        if any(bx0 <= cx <= bx1 and by0 <= cy <= by1 for bx0, by0, bx1, by1 in boxes):
            continue
        if y1 <= top and y0 >= floor:
            lines.setdefault((block_no, line_no), []).append(text)
    full = "\n".join(" ".join(parts) for _, parts in sorted(lines.items())).strip()
    return full[-max_chars:].lstrip() if len(full) > max_chars else full
