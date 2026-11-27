"""Verify a claim against a table cell (row, column, value, quality).

This module is pure: the audit service resolves the table id and fetches facts,
then passes the candidate cells here.  It complements the text-level checker:
the text checker asks "does the chunk contain these words/numbers"; this one asks
"is this the value at the claimed row and column, and is that table trustworthy".
"""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Sequence
from dataclasses import dataclass
from decimal import Decimal
from typing import Any

from .claims import extract_number_units, extract_numbers

_NUMERIC_CELL = re.compile(r"^[+\-]?[\d,，.]+\s*(?:%|‰)?$")


@dataclass(frozen=True)
class TableClaim:
    row: str
    col: str
    table_id: str | None = None
    value: str | None = None


@dataclass(frozen=True)
class TableCell:
    table_id: str | None
    row_label: str
    col_label: str
    value_text: str
    value_num: float | None = None
    unit: str | None = None
    table_quality: dict[str, Any] | None = None
    chunk_id: str | None = None
    source_path: str | None = None
    page: int | None = None


def _normalize(text: str) -> str:
    text = unicodedata.normalize("NFKC", text or "")
    return re.sub(r"\s+", "", text).casefold()


def _units_compatible(
    left: tuple[str | None, Decimal] | None,
    right: tuple[str | None, Decimal] | None,
) -> bool:
    if left is None or right is None:
        return True
    left_family, left_scale = left
    right_family, right_scale = right
    if left_scale != right_scale:
        return False
    return left_family is None or right_family is None or left_family == right_family


def _unit_mismatches(
    claim_text: str, cell_value: str
) -> list[dict[str, Any]]:
    claim_units = extract_number_units(claim_text)
    cell_units = extract_number_units(cell_value)
    mismatches: list[dict[str, Any]] = []
    for number, units in claim_units.items():
        seen = cell_units.get(number)
        if not seen:
            continue
        if any(
            _units_compatible(claim_unit, cell_unit)
            for claim_unit in units
            for cell_unit in seen
        ):
            continue
        mismatches.append(
            {
                "number": str(number),
                "claim_units": sorted(
                    unit[0] + ":" + str(unit[1]) if unit else "none"
                    for unit in units
                ),
                "cell_units": sorted(
                    unit[0] + ":" + str(unit[1]) if unit else "none"
                    for unit in seen
                ),
            }
        )
    return mismatches


def _numeric_cell(value: str) -> bool:
    return bool(_NUMERIC_CELL.fullmatch(_normalize(value)))


def _value_match(
    claim_text: str, claim_value: str | None, cell: TableCell
) -> tuple[bool, list[str], list[dict[str, Any]]]:
    """Return (matched, missing_numbers, unit_mismatches)."""
    target = claim_value or claim_text
    cell_value = cell.value_text or ""
    if not cell_value.strip():
        return False, [], []
    target_numbers = extract_numbers(target)
    cell_numbers = extract_numbers(cell_value)
    mismatches = _unit_mismatches(target, cell_value)

    # A short numeric cell ("8") must not match a longer number ("2018");
    # compare numbers before using containment.
    if _numeric_cell(cell_value):
        if cell_numbers and cell_numbers <= target_numbers:
            return True, [], mismatches
        return False, sorted(str(number) for number in target_numbers - cell_numbers), mismatches

    target_norm = _normalize(target)
    cell_norm = _normalize(cell_value)
    if target_norm and (target_norm == cell_norm or cell_norm in target_norm):
        return True, [], mismatches

    if target_numbers and cell_numbers:
        missing = target_numbers - cell_numbers
        if not missing and not mismatches:
            return True, [], []
        return False, sorted(str(number) for number in missing), mismatches
    return False, [], mismatches


def _quality_status(cell: TableCell) -> str | None:
    quality = cell.table_quality or {}
    status = quality.get("status")
    return str(status) if status else None


def _table_check(
    table_claim: TableClaim, cell: TableCell | None, **extra: Any
) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "table_id": table_claim.table_id,
        "row": table_claim.row,
        "col": table_claim.col,
    }
    if cell is not None:
        payload.update(
            {
                "matched_table_id": cell.table_id,
                "matched_row": cell.row_label,
                "matched_col": cell.col_label,
                "value": cell.value_text,
                "unit": cell.unit,
                "table_quality": cell.table_quality,
                "chunk_id": cell.chunk_id,
                "source_path": cell.source_path,
                "page": cell.page,
            }
        )
    payload.update(extra)
    return payload


def _result(
    status: str,
    reason: str | None,
    *,
    table_check: dict[str, Any],
    coverage: float = 0.0,
    numbers_ok: bool = False,
    missing_numbers: list[str] | None = None,
    unit_mismatches: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    return {
        "status": status,
        "coverage": coverage,
        "numbers_ok": numbers_ok,
        "missing_numbers": missing_numbers or [],
        "unit_mismatches": unit_mismatches or [],
        "missing_terms": [],
        "negation_unverified": False,
        "direction_unverified": False,
        "reason": reason,
        "evidence": [],
        "table_check": table_check,
    }


def assess_table_claim(
    claim_text: str,
    table_claim: TableClaim,
    cells: Sequence[TableCell],
) -> dict[str, Any]:
    """Assess one table claim against candidate facts for its row/column."""
    candidates = list(cells)
    if table_claim.table_id:
        candidates = [
            cell for cell in candidates if cell.table_id == table_claim.table_id
        ]
    if not candidates:
        return _result(
            "unsupported",
            "cell_not_found",
            table_check=_table_check(table_claim, None),
        )

    table_ids = {cell.table_id for cell in candidates if cell.table_id}
    if len(table_ids) > 1:
        return _result(
            "partial",
            "ambiguous_table",
            table_check=_table_check(
                table_claim,
                candidates[0],
                candidate_values=sorted(
                    {cell.value_text for cell in candidates}
                )[:10],
            ),
        )

    distinct = {
        (_normalize(cell.value_text), cell.unit or "") for cell in candidates
    }
    if len(distinct) > 1:
        return _result(
            "partial",
            "ambiguous_cell",
            table_check=_table_check(
                table_claim,
                candidates[0],
                candidate_values=sorted(
                    {cell.value_text for cell in candidates}
                )[:10],
            ),
        )

    cell = candidates[0]
    matched, missing_numbers, unit_mismatches = _value_match(
        claim_text, table_claim.value, cell
    )
    quality = _quality_status(cell)
    table_check = _table_check(table_claim, cell)

    if unit_mismatches and not missing_numbers:
        return _result(
            "unsupported",
            "unit_mismatch",
            table_check=table_check,
            unit_mismatches=unit_mismatches,
        )
    if not matched:
        return _result(
            "unsupported",
            "cell_value_mismatch",
            table_check=table_check,
            missing_numbers=missing_numbers,
            unit_mismatches=unit_mismatches,
        )
    if quality == "abstain":
        return _result(
            "unsupported",
            "table_quality_abstain",
            table_check=table_check,
            coverage=1.0,
            numbers_ok=True,
        )
    if quality == "review":
        return _result(
            "partial",
            "table_quality_review",
            table_check=table_check,
            coverage=1.0,
            numbers_ok=True,
        )
    if quality == "ok":
        return _result(
            "supported",
            None,
            table_check=table_check,
            coverage=1.0,
            numbers_ok=True,
        )
    return _result(
        "partial",
        "table_quality_unknown",
        table_check=table_check,
        coverage=1.0,
        numbers_ok=True,
    )
