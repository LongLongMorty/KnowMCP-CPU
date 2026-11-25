"""Table-quality states shared by parsers, citations and facts.

The quality is a risk signal, not an accuracy guarantee.  Image tables are
always ``review`` or ``abstain``: a blind check found high-confidence grids
with merged columns, so no image grid is trusted blindly.  Structured formats
are ``ok`` because their grid is read from the source; native-PDF tables are
always ``review`` because row merging survives the word-geometry signals.  Old
PDF indexes without signals stay ``unknown``.
"""

from __future__ import annotations

from typing import Any

TABLE_QUALITY_STATUSES = ("ok", "review", "abstain", "unknown")

# Provisional thresholds.  They must be validated on a new blind set; the
# already-seen 024/026 tables are regression cases, not tuning data.
ABSTAIN_CONFIDENCE = 0.3
# Image tables are never ok: a 65-image blind check found the single ok table
# had two columns merged (confidence 1.0), so no cheap signal is trustworthy.
# This threshold only decides whether to report low_row_density.
LOW_ROW_DENSITY = 0.6

# Formats whose grid is read straight from the source, with no reconstruction.
# A table-quality signal would be pretending: there is nothing to reconstruct.
STRUCTURED_TABLE_SOURCES = frozenset(
    {"csv", "tsv", "markdown", "html", "xlsx", "xls", "docx"}
)

# Native-PDF tables are rebuilt from word coordinates; these thresholds are
# deliberately strict and provisional, since no general labelled set exists.
PDF_HEADER_COVERAGE = 0.8
PDF_ROW_CONSISTENCY = 0.9
PDF_FILL_RATE = 0.5
PDF_LABEL_COVERAGE = 0.8

# ok is only for the narrow clean case validated on the 37-table check:
# short unique headers, at least three rows, dense cells and no long text.
PDF_OK_FILL_RATE = 0.8
PDF_MAX_CELL_CHARS = 80
PDF_HEADER_MAX_CHARS = 24
PDF_MIN_ROWS = 3


def _as_float(value: Any) -> float | None:
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _empty_data_column(grid: dict[str, Any]) -> bool:
    """True when a data column holds no value at all.

    A fully empty column usually means two columns were merged into one cell
    (086: ``field_id`` and ``slug`` collapsed, leaving ``field_id`` blank for
    every row).  Confidence and row density do not see this failure.
    """
    rows = int(grid.get("n_rows") or 0)
    cols = int(grid.get("n_cols") or 0)
    header_rows = int(grid.get("header_rows") or 0)
    header_cols = int(grid.get("header_cols") or 0)
    if rows <= header_rows or cols <= header_cols:
        return False
    filled = [False] * cols
    has_data = False
    for cell in grid.get("cells", []):
        value = cell.get("value")
        if value is None or not str(value).strip():
            continue
        r = int(cell.get("r") or 0)
        rs = max(1, int(cell.get("rowspan") or 1))
        if r + rs <= header_rows:
            continue
        has_data = True
        c = int(cell.get("c") or 0)
        for dc in range(max(1, int(cell.get("colspan") or 1))):
            if 0 <= c + dc < cols:
                filled[c + dc] = True
    if not has_data:
        return False
    return any(not filled[c] for c in range(header_cols, cols))


def _quality(
    *,
    status: str,
    reasons: list[str],
    confidence: float | None,
    strategy: str | None,
    coverage: float | None,
    row_density: float | None,
    source: str,
) -> dict[str, Any]:
    return {
        "status": status,
        "reasons": list(dict.fromkeys(reasons)),
        "confidence": confidence,
        "strategy": strategy,
        "coverage": coverage,
        "row_density": row_density,
        "source": source,
    }


def quality_from_grid(grid: dict[str, Any]) -> dict[str, Any]:
    """Build ``table_quality`` from a ``TableGrid.to_dict()`` payload."""
    rows = int(grid.get("n_rows") or 0)
    cols = int(grid.get("n_cols") or 0)
    confidence = _as_float(grid.get("confidence"))
    coverage = _as_float(grid.get("coverage"))
    row_density = _as_float(grid.get("row_density"))
    strategy = grid.get("strategy") or None
    empty_column = _empty_data_column(grid)
    reasons: list[str] = []

    if rows <= 0 or cols <= 0:
        status = "abstain"
        reasons.append("no_grid")
    elif confidence is not None and confidence < ABSTAIN_CONFIDENCE:
        status = "abstain"
        reasons.append("low_confidence")
        if grid.get("needs_review"):
            reasons.append("needs_review")
        if row_density is not None and row_density < LOW_ROW_DENSITY:
            reasons.append("low_row_density")
    else:
        status = "review"
        reasons.append("image_table_review_policy")
        if empty_column:
            reasons.append("empty_data_column")
        if confidence is None:
            reasons.append("missing_confidence")
        if grid.get("needs_review"):
            reasons.append("needs_review")
        if row_density is None:
            reasons.append("missing_row_density")
        elif row_density < LOW_ROW_DENSITY:
            reasons.append("low_row_density")

    return _quality(
        status=status,
        reasons=reasons,
        confidence=confidence,
        strategy=strategy,
        coverage=coverage,
        row_density=row_density,
        source="image_grid",
    )


def structured_quality(source: str) -> dict[str, Any]:
    """Quality for tables read directly from the source grid.

    CSV, Markdown, HTML, Excel and DOCX are not reconstructed from pixels or
    word geometry, so there is no parsing step whose failure we could measure.
    ``ok`` here means "the grid is the source grid", not "the source is true".
    """
    return _quality(
        status="ok",
        reasons=["structured_source"],
        confidence=1.0,
        strategy="structured",
        coverage=None,
        row_density=None,
        source=source,
    )


def quality_from_pdf_signals(
    *,
    header_coverage: float,
    row_consistency: float,
    fill_rate: float,
    label_coverage: float,
    header_max_chars: int = 0,
    header_unique: bool = True,
    max_cell_chars: int = 0,
    n_rows: int = 0,
) -> dict[str, Any]:
    """Quality for a native-PDF table rebuilt from word coordinates.

    ``ok`` only when every signal is clean *and* headers are short and unique,
    the table has at least three rows and no cell is long.  That narrow rule was
    validated on 37 tables after the row-merge fix: 7 clean financial tables
    qualified, while the garbled ones (077/060/063, absorbed header rows) were
    excluded.  Everything else is ``review`` with diagnostic reasons.
    """
    reasons: list[str] = []
    if header_coverage < PDF_HEADER_COVERAGE:
        reasons.append("low_header_coverage")
    if row_consistency < PDF_ROW_CONSISTENCY:
        reasons.append("inconsistent_columns")
    if fill_rate < PDF_FILL_RATE:
        reasons.append("low_fill_rate")
    if label_coverage < PDF_LABEL_COVERAGE:
        reasons.append("low_label_coverage")
    if max_cell_chars > PDF_MAX_CELL_CHARS:
        reasons.append("long_cell")
    if header_max_chars > PDF_HEADER_MAX_CHARS:
        reasons.append("long_header")
    if not header_unique:
        reasons.append("duplicate_headers")
    if n_rows < PDF_MIN_ROWS:
        reasons.append("too_few_rows")

    ok = (
        not reasons
        and header_coverage >= 1.0
        and row_consistency >= 1.0
        and fill_rate >= PDF_OK_FILL_RATE
        and label_coverage >= 1.0
    )
    return _quality(
        status="ok" if ok else "review",
        reasons=[] if ok else ["pdf_table_review_policy", *reasons],
        confidence=round(
            min(header_coverage, row_consistency, fill_rate, label_coverage), 3
        ),
        strategy="words",
        coverage=None,
        row_density=round(fill_rate, 3),
        source="pdf",
    )


def unknown_quality(
    source: str | None,
    reason: str = "quality_signal_unavailable",
) -> dict[str, Any]:
    """Quality for sources that do not provide a confidence signal."""
    return _quality(
        status="unknown",
        reasons=[reason],
        confidence=None,
        strategy=None,
        coverage=None,
        row_density=None,
        source=source or "unknown",
    )


def _is_table_metadata(metadata: dict[str, Any]) -> bool:
    # Local import keeps models.py -> table_quality free of a parser-package
    # import cycle at module load time.
    from .parsers.table_contract import is_table_metadata

    return is_table_metadata(metadata)


def quality_for_metadata(metadata: dict[str, Any]) -> dict[str, Any] | None:
    """Return quality for a block/chunk, deriving it when possible.

    Existing ``table_quality`` wins.  Old image chunks that only have
    ``table_grid`` are scored on read, so old indexes do not need a rebuild to
    expose their risk.  Other table blocks are explicitly ``unknown``.
    """
    existing = metadata.get("table_quality")
    if isinstance(existing, dict) and existing.get("status"):
        return existing
    if metadata.get("kind") == "image":
        grid = metadata.get("table_grid")
        if isinstance(grid, dict):
            return quality_from_grid(grid)
        # Old image chunks without a grid: state the absence of a signal
        # instead of returning None (which reads as "nothing to check").
        return unknown_quality("image")
    if _is_table_metadata(metadata):
        source = str(metadata.get("table_source") or "unknown")
        if source in STRUCTURED_TABLE_SOURCES:
            return structured_quality(source)
        # Old PDF chunks have no stored signals; new ones carry table_quality.
        return unknown_quality(source)
    return None


def review_required(quality: dict[str, Any] | None) -> bool:
    """True when a consumer must verify the table before trusting its facts."""
    return bool(quality and quality.get("status") in {"review", "abstain"})


# Readers ignore quality when it only appears in citation metadata.  Putting the
# same instruction in the returned text changed wrong answers from 20/20 to 0/20
# on a controlled misalignment set, so the text channel is the one that works.
REVIEW_WARNING = (
    "IMPORTANT: This table is flagged for review. The structured grid may contain "
    "misaligned values. Before answering, cross-check the requested cell against "
    "the raw OCR text. If they disagree, trust the raw OCR."
)


def warning_for_quality(quality: dict[str, Any] | None) -> str | None:
    """Text warning to prepend to a table chunk, or None when it is safe."""
    return REVIEW_WARNING if review_required(quality) else None


# Facts are a different channel: the payload carries cell values but no raw
# evidence, so the warning must point at another tool instead of inline text.
FACTS_REVIEW_WARNING = (
    "IMPORTANT: One or more facts below come from a table flagged for review. "
    "The structured values may be misaligned. Before quoting them, verify with "
    "search or read_context against the raw OCR or the source page. If they "
    "disagree, trust the source."
)


def facts_warning_for(results: list[dict[str, Any]]) -> str | None:
    """Text warning for a ``lookup_facts`` payload, or None when all are safe."""
    if any(item.get("review_required") for item in results):
        return FACTS_REVIEW_WARNING
    return None
