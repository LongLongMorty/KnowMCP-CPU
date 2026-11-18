from __future__ import annotations

import copy
import json
import runpy
from pathlib import Path

import pytest


@pytest.fixture(scope="module")
def b0():
    return runpy.run_path(str(Path(__file__).parents[1] / "scripts" / "bench_pdf_tables.py"))


@pytest.mark.parametrize("text,needle,expected", [
    ("39,281,891", "39", False),
    ("1,039", "39", False),
    ("116.10", "16.1", False),
    ("(1,104,786)", "1,104,786", True),
    ("15.63 美仙", "15.63美仙", True),
    ("研發\n費用", "研發費用", True),
])
def test_evidence_does_not_match_partial_numbers(b0, text, needle, expected):
    assert b0["contains"](text, needle) is expected


def test_do_not_glue_adjacent_numeric_cells_or_confuse_rows(b0):
    case = {"id": "x", "file": "x.pdf", "canonical_page": 1,
            "category": "income", "evidence": ["Revenue", "123,456"]}
    page = {"tables": [{"table_id": "t", "rows": [["Revenue", "123,456", "987,654"]]}]}
    assert b0["match_case"](page, case)["same_row"]
    page["tables"][0]["rows"] = [["Revenue", "987,654"], ["Other", "123,456"]]
    result = b0["match_case"](page, case)
    assert result["same_table"]
    assert result["expected_value_present"]
    assert not result["same_row"]


def test_empty_columns_and_parenthesis_fragments_are_only_signals(b0):
    result = b0["grid_signals"]([["Revenue", "123", None, ""], ["Expense", "(24", ")", ""]])
    assert result["all_empty_columns"] == [3]
    assert result["symbol_only_cells"] == 1
    assert not result["ragged"]


def review_fixture():
    review = {"case_id": "x", "file": "x.pdf", "page": 1, "table_id": "hash:p1:t0",
              "row": 0, "column": 1, "value_raw": "123", "period_raw": "2025",
              "unit_raw": "USD thousand", "metric_raw": "Revenue", "reviewer": "test",
              "notes": "verified", "correct": True,
              "checks": dict.fromkeys(["metric", "period", "value", "currency", "unit"], True)}
    lookup = {("x.pdf", 1): {"tables": [{"table_id": "hash:p1:t0", "rows": [["Revenue", "123"]]}]}}
    cases = [{"id": "x", "file": "x.pdf", "canonical_page": 1}]
    return review, lookup, cases


def test_field_review_rejects_stale_cells_and_missing_semantics(b0):
    review, lookup, cases = review_fixture()
    assert b0["validate_reviews"]([review], lookup, cases)
    for patch in ({"value_raw": "999"}, {"period_raw": ""}, {"row": -1},
                  {"checks": {"value": True}}, {"correct": False}, {"page": 2}):
        changed = {**review, **patch}
        with pytest.raises((ValueError, KeyError)):
            b0["validate_reviews"]([changed], lookup, cases)
    with pytest.raises(ValueError, match="Duplicate"):
        b0["validate_reviews"]([review, review], lookup, cases)


def test_finding_every_answer_does_not_pass_without_field_review(b0, tmp_path, monkeypatch):
    table = {"table_id": "t", "rows": [["Revenue", "123"]], "bbox": [0, 0, 100, 100],
             "signals": b0["grid_signals"]([["Revenue", "123"]]), "header": {"names": ["Metric", "2025"]}}
    cases = [{"id": f"A{i:02d}-05" if i < 5 else f"A{i:02d}-01", "file": "x.pdf",
              "canonical_page": 1, "category": "balance_sheet" if i < 5 else "income",
              "evidence": ["Revenue", "123"]} for i in range(30)]
    page = {"file": "x.pdf", "file_hash": "hash", "page": 1, "errors": [], "tables": [table]}
    (tmp_path / "pages.jsonl").write_text(json.dumps(page) + "\n", encoding="utf-8")
    config = {"recipe": b0["RECIPE"], "strategy": "lines", "policy": b0["POLICY"],
              "files": [{"file": "x.pdf", "pages": 1}], "cases_sha256": b0["cases_digest"](cases)}
    b0["save"](tmp_path / "config.json", config)
    b0["save"](tmp_path / "resources.json", {"elapsed_seconds": 1, "peak_rss_mb": 100})
    result = b0["analyze"](tmp_path, cases)
    assert all(result["screening"].values())
    assert result["decision"] == "hold_pending_field_review"
    changed = copy.deepcopy(cases)
    changed[0]["evidence"][-1] = "999"
    with pytest.raises(ValueError, match="Question set changed"):
        b0["analyze"](tmp_path, changed)
    page["errors"] = ["PDF parse failed"]
    (tmp_path / "pages.jsonl").write_text(json.dumps(page) + "\n", encoding="utf-8")
    assert b0["analyze"](tmp_path, cases)["decision"] == "hold_repair_extraction"
    queries = tmp_path / "queries.json"
    queries.write_text(json.dumps(cases), encoding="utf-8")
    monkeypatch.setattr("sys.argv", ["bench_pdf_tables.py", "--corpus", str(tmp_path),
                                   "--out-dir", str(tmp_path), "--queries", str(queries),
                                   "--analyze-only", "--fail-on-hold"])
    with pytest.raises(SystemExit) as raised:
        b0["main"]()
    assert raised.value.code == 2


def test_native_pdf_grid_keeps_cell_coordinates(b0, tmp_path):
    pymupdf = pytest.importorskip("pymupdf")
    path = tmp_path / "grid.pdf"
    with pymupdf.open() as doc:
        page = doc.new_page(width=300, height=200)
        for x in (20, 150, 280):
            page.draw_line((x, 20), (x, 140))
        for y in (20, 60, 100, 140):
            page.draw_line((20, y), (280, y))
        for y, text, value in ((45, "Metric", "2025"), (85, "Revenue", "123"), (125, "Assets", "456")):
            page.insert_text((30, y), text)
            page.insert_text((165, y), value)
        doc.save(path)
    with pymupdf.open(path) as doc:
        result = b0["extract_page"](doc[0], path, "hash", "lines")
    assert not result["errors"]
    table = result["tables"][0]
    assert table["rows"][1] == ["Revenue", "123"]
    assert len(table["row_cells"][1][1]) == 4
    assert table["header"]["names"] == ["Metric", "2025"]
