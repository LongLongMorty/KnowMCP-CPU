from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

from eval_table_claim_support import (  # noqa: E402
    parse_question_labels,
    reconstruct_true_grid,
    replay,
    summarize,
)


def write_gold(data_dir: Path, table_id: str, grid: dict) -> None:
    target = data_dir / "structure_gold" / f"{table_id}.json"
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(json.dumps(grid, ensure_ascii=False), encoding="utf-8")


def simple_grid() -> dict:
    return {
        "n_rows": 3,
        "n_cols": 2,
        "header_rows": 1,
        "header_cols": 1,
        "cells": [
            {"r": 0, "c": 1, "value": "Col"},
            {"r": 1, "c": 0, "value": "Row1"},
            {"r": 1, "c": 1, "value": "236"},
            {"r": 2, "c": 0, "value": "Row2"},
            {"r": 2, "c": 1, "value": "17"},
        ],
    }


def merged_grid() -> dict:
    return {
        "n_rows": 3,
        "n_cols": 3,
        "header_rows": 2,
        "header_cols": 1,
        "cells": [
            {"r": 0, "c": 1, "value": "Group", "colspan": 2},
            {"r": 1, "c": 1, "value": "Inland"},
            {"r": 1, "c": 2, "value": "Total"},
            {"r": 2, "c": 0, "value": "Row1"},
            {"r": 2, "c": 1, "value": "236"},
            {"r": 2, "c": 2, "value": "297"},
        ],
    }


def test_parse_question_labels() -> None:
    assert parse_question_labels("在表格中，行「A」、列「B」对应的值是多少？") == (
        "A",
        "B",
    )
    assert parse_question_labels("请提取“课程代码/Course Code”对应的值。") is None


def test_reconstruct_true_grid_keeps_spaced_labels() -> None:
    raw = (
        "Item  1Q2017  2Q2017\n"
        "Wrong Dose  57  88\n"
        "Procedure Not Followed  62  94\n"
    )
    headers, rows = reconstruct_true_grid(raw, 3)
    assert headers == ["Item", "1Q2017", "2Q2017"]
    assert rows[0] == ["Wrong Dose", "57", "88"]
    assert rows[1] == ["Procedure Not Followed", "62", "94"]


def test_exact_arm_rejects_wrong_value(tmp_path: Path) -> None:
    write_gold(tmp_path, "t1", simple_grid())
    case = {
        "id": "real-t1-r1c1",
        "kind": "real",
        "table": "t1",
        "gold": "236",
        "question": "在表格中，行「Row1」、列「Col」对应的值是多少？",
    }
    results = {
        "real-t1-r1c1": {"value": "297", "answer": "297", "correct": False},
        "real-t1-r2c1": {"value": "17", "answer": "17", "correct": True},
    }
    case_ok = {**case, "id": "real-t1-r2c1", "gold": "17"}
    case_ok["question"] = "在表格中，行「Row2」、列「Col」对应的值是多少？"
    records = replay(
        [case, case_ok], results, arms=("exact",), data_dir=tmp_path
    )
    by_id = {record["id"]: record for record in records}
    assert by_id["real-t1-r1c1"]["status"] == "unsupported"
    assert by_id["real-t1-r1c1"]["reason"] == "cell_value_mismatch"
    assert by_id["real-t1-r2c1"]["status"] == "supported"


def test_lookup_arm_reports_merged_header_ambiguity(tmp_path: Path) -> None:
    write_gold(tmp_path, "t2", merged_grid())
    case = {
        "id": "real-t2-r2c1",
        "kind": "real",
        "table": "t2",
        "gold": "236",
        "question": "在表格中，行「Row1」、列「Group」对应的值是多少？",
    }
    results = {
        "real-t2-r2c1": {"value": "236", "answer": "236", "correct": True},
    }
    records = replay(
        [case], results, arms=("exact", "lookup"), data_dir=tmp_path
    )
    by_arm = {record["arm"]: record for record in records}
    assert by_arm["exact"]["status"] == "supported"
    assert by_arm["lookup"]["candidates"] == 2
    assert by_arm["lookup"]["status"] == "partial"
    assert by_arm["lookup"]["reason"] == "ambiguous_cell"

    summary = summarize(records, "lookup")
    assert summary["correct_supported"] == 0
    assert [item["id"] for item in summary["correct_not_supported"]] == [
        "real-t2-r2c1"
    ]


def test_lookup_arm_skips_cases_without_labels(tmp_path: Path) -> None:
    case = {
        "id": "real-t3-q1",
        "kind": "real",
        "table": "t3",
        "gold": "x",
        "question": "请提取“课程名称”对应的值。",
    }
    results = {"real-t3-q1": {"value": "x", "answer": "x", "correct": True}}
    records = replay([case], results, arms=("lookup",), data_dir=tmp_path)
    assert records[0]["outcome"] == "skipped"
    assert records[0]["skip_reason"] == "no_row_col_labels"


def test_corrupted_arm_rejects_correct_synthetic_answer(tmp_path: Path) -> None:
    case = {
        "id": "syn-t4-shift-r1c1",
        "kind": "synthetic",
        "table": "t4",
        "gold": "15",
        "question": "在表格中，行「Wrong Dose」、列「1Q2017」对应的值是多少？",
        "raw_text": "Item  1Q2017  2Q2017\nWrong Dose  15  53\n",
        "grid": {
            "n_rows": 2,
            "n_cols": 3,
            "header_rows": 1,
            "header_cols": 1,
            "cells": [
                {"r": 0, "c": 0, "value": "Item"},
                {"r": 0, "c": 1, "value": "1Q2017"},
                {"r": 0, "c": 2, "value": "2Q2017"},
                {"r": 1, "c": 0, "value": "Wrong Dose"},
                {"r": 1, "c": 1, "value": "88"},
                {"r": 1, "c": 2, "value": "53"},
            ],
        },
    }
    results = {"syn-t4-shift-r1c1": {"value": "15", "answer": "15", "correct": True}}
    records = replay(
        [case], results, arms=("exact", "corrupted"), data_dir=tmp_path
    )
    by_arm = {record["arm"]: record for record in records}
    assert by_arm["exact"]["status"] == "supported"
    assert by_arm["corrupted"]["candidates"] == 1
    assert by_arm["corrupted"]["status"] == "unsupported"
    assert by_arm["corrupted"]["reason"] == "cell_value_mismatch"
