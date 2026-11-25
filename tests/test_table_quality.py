from __future__ import annotations

from knowmcp.table_quality import (
    FACTS_REVIEW_WARNING,
    REVIEW_WARNING,
    facts_warning_for,
    quality_for_metadata,
    quality_from_grid,
    quality_from_pdf_signals,
    review_required,
    unknown_quality,
    warning_for_quality,
)


def _filled_grid(**overrides) -> dict:
    grid = {
        "n_rows": 3,
        "n_cols": 3,
        "header_rows": 1,
        "header_cols": 1,
        "confidence": 0.97,
        "coverage": 0.95,
        "strategy": "box",
        "needs_review": False,
        "row_density": 0.7,
        "cells": [
            {"r": 0, "c": 0, "value": "Item"},
            {"r": 0, "c": 1, "value": "A"},
            {"r": 0, "c": 2, "value": "B"},
            {"r": 1, "c": 0, "value": "x"},
            {"r": 1, "c": 1, "value": "1"},
            {"r": 1, "c": 2, "value": "2"},
            {"r": 2, "c": 0, "value": "y"},
            {"r": 2, "c": 1, "value": "3"},
            {"r": 2, "c": 2, "value": "4"},
        ],
    }
    grid.update(overrides)
    return grid


def test_quality_from_grid_is_never_ok_for_images() -> None:
    # Even a perfect-looking grid stays review: the blind check found a
    # confidence-1.0 grid with two columns merged.
    quality = quality_from_grid(_filled_grid())
    assert quality["status"] == "review"
    assert quality["reasons"] == ["image_table_review_policy"]
    assert quality["source"] == "image_grid"
    assert quality["confidence"] == 0.97
    assert quality["coverage"] == 0.95
    assert review_required(quality) is True


def test_quality_from_grid_reviews_empty_data_column() -> None:
    grid = _filled_grid()
    # Drop column 2 from every data row: two columns were merged into one.
    grid["cells"] = [
        cell for cell in grid["cells"] if not (cell["c"] == 2 and cell["r"] >= 1)
    ]
    quality = quality_from_grid(grid)
    assert quality["status"] == "review"
    assert "empty_data_column" in quality["reasons"]
    assert review_required(quality) is True


def test_quality_from_grid_reviews_low_row_density() -> None:
    quality = quality_from_grid(
        {
            "n_rows": 5,
            "n_cols": 8,
            "confidence": 0.792,
            "strategy": "box",
            "needs_review": False,
            "row_density": 0.31,
        }
    )
    assert quality["status"] == "review"
    assert quality["reasons"] == ["image_table_review_policy", "low_row_density"]
    assert review_required(quality) is True


def test_quality_from_grid_reviews_needs_review_flag() -> None:
    quality = quality_from_grid(
        {
            "n_rows": 11,
            "n_cols": 6,
            "confidence": 0.5,
            "needs_review": True,
            "row_density": 0.6,
        }
    )
    assert quality["status"] == "review"
    assert quality["reasons"] == ["image_table_review_policy", "needs_review"]


def test_quality_from_grid_abstains_on_low_confidence() -> None:
    quality = quality_from_grid(
        {
            "n_rows": 9,
            "n_cols": 8,
            "confidence": 0.167,
            "needs_review": True,
            "row_density": 0.89,
        }
    )
    assert quality["status"] == "abstain"
    assert quality["reasons"] == ["low_confidence", "needs_review"]
    assert review_required(quality) is True


def test_quality_from_grid_abstains_without_grid() -> None:
    quality = quality_from_grid({"n_rows": 0, "n_cols": 0})
    assert quality["status"] == "abstain"
    assert quality["reasons"] == ["no_grid"]


def test_quality_from_grid_reviews_missing_confidence() -> None:
    quality = quality_from_grid(
        {"n_rows": 3, "n_cols": 3, "needs_review": False, "row_density": 0.7}
    )
    assert quality["status"] == "review"
    assert quality["reasons"] == ["image_table_review_policy", "missing_confidence"]


def test_quality_for_metadata_image_grid() -> None:
    metadata = {
        "kind": "image",
        "table_grid": {
            "n_rows": 5,
            "n_cols": 8,
            "confidence": 0.792,
            "needs_review": False,
            "row_density": 0.31,
        },
    }
    quality = quality_for_metadata(metadata)
    assert quality is not None
    assert quality["status"] == "review"
    assert quality["source"] == "image_grid"


def test_quality_for_metadata_table_is_unknown() -> None:
    quality = quality_for_metadata({"kind": "table", "table_source": "pdf"})
    assert quality is not None
    assert quality["status"] == "unknown"
    assert quality["source"] == "pdf"
    assert quality["reasons"] == ["quality_signal_unavailable"]
    assert review_required(quality) is False


def test_quality_for_metadata_existing_wins() -> None:
    existing = {"status": "ok", "reasons": [], "source": "manual"}
    assert quality_for_metadata({"table_quality": existing}) is existing


def test_quality_for_metadata_structured_source_is_ok() -> None:
    for source in ("csv", "tsv", "markdown", "html", "xlsx", "xls", "docx"):
        quality = quality_for_metadata({"kind": "table", "table_source": source})
        assert quality is not None
        assert quality["status"] == "ok"
        assert quality["source"] == source
        assert quality["reasons"] == ["structured_source"]


def _clean_pdf_signals(**overrides) -> dict:
    values = dict(
        header_coverage=1.0,
        row_consistency=1.0,
        fill_rate=0.9,
        label_coverage=1.0,
        header_max_chars=10,
        header_unique=True,
        max_cell_chars=20,
        n_rows=5,
    )
    values.update(overrides)
    return values


def test_quality_from_pdf_signals_clean_is_ok() -> None:
    # Validated on 37 tables after the row-merge fix: only short, unique
    # headers, >=3 rows and no long cells qualify.
    quality = quality_from_pdf_signals(**_clean_pdf_signals())
    assert quality["status"] == "ok"
    assert quality["reasons"] == []
    assert quality["source"] == "pdf"
    assert quality["row_density"] == 0.9
    assert review_required(quality) is False


def test_quality_from_pdf_signals_structural_defects_review() -> None:
    for overrides, reason in (
        ({"max_cell_chars": 200}, "long_cell"),
        ({"header_max_chars": 60}, "long_header"),
        ({"header_unique": False}, "duplicate_headers"),
        ({"n_rows": 2}, "too_few_rows"),
        ({"fill_rate": 0.6}, "pdf_table_review_policy"),
    ):
        quality = quality_from_pdf_signals(**_clean_pdf_signals(**overrides))
        assert quality["status"] == "review"
        assert reason in quality["reasons"]


def test_quality_from_pdf_signals_lists_failures() -> None:
    quality = quality_from_pdf_signals(
        header_coverage=0.5,
        row_consistency=0.7,
        fill_rate=0.3,
        label_coverage=0.2,
        header_max_chars=60,
        header_unique=False,
        max_cell_chars=200,
        n_rows=2,
    )
    assert quality["status"] == "review"
    assert quality["reasons"] == [
        "pdf_table_review_policy",
        "low_header_coverage",
        "inconsistent_columns",
        "low_fill_rate",
        "low_label_coverage",
        "long_cell",
        "long_header",
        "duplicate_headers",
        "too_few_rows",
    ]
    assert quality["confidence"] == 0.2
    assert review_required(quality) is True


def test_quality_for_metadata_non_table_is_none() -> None:
    assert quality_for_metadata({"kind": "page", "page": 1}) is None


def test_quality_for_metadata_image_without_grid_is_unknown() -> None:
    quality = quality_for_metadata({"kind": "image"})
    assert quality is not None
    assert quality["status"] == "unknown"
    assert quality["reasons"] == ["quality_signal_unavailable"]
    assert warning_for_quality(quality) is None


def test_unknown_quality_source_fallback() -> None:
    assert unknown_quality(None)["source"] == "unknown"
    assert review_required(None) is False
    assert review_required({"status": "unknown"}) is False


def test_warning_for_quality_only_covers_review_and_abstain() -> None:
    assert warning_for_quality({"status": "review"}) == REVIEW_WARNING
    assert warning_for_quality({"status": "abstain"}) == REVIEW_WARNING
    assert warning_for_quality({"status": "ok"}) is None
    assert warning_for_quality({"status": "unknown"}) is None
    assert warning_for_quality(None) is None


def test_facts_warning_only_when_any_fact_requires_review() -> None:
    assert facts_warning_for([]) is None
    assert facts_warning_for([{"review_required": False}]) is None
    assert facts_warning_for([{"review_required": True}]) == FACTS_REVIEW_WARNING
    assert (
        facts_warning_for([{"review_required": False}, {"review_required": True}])
        == FACTS_REVIEW_WARNING
    )
