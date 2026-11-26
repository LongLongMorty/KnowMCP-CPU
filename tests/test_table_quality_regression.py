"""Run the table-quality golden snapshot from pytest.

The fast tier parses native PDFs and the structured workbook (about one
second).  The slow tier runs OCR over two scanned PDFs and four images (about
two minutes) and is opt-in:

    $env:KNOWMCP_TABLE_REGRESSION = "1"
    pytest tests/test_table_quality_regression.py -q

The source corpus is gitignored; without it the data-dependent tests skip.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts" / "table_quality_regression.py"
DATASET = ROOT / "data" / "multimodal_table_recognition"
FIXTURE = ROOT / "tests" / "fixtures" / "table_quality" / "expected.json"

DATA_AVAILABLE = DATASET.is_dir() and FIXTURE.exists()
requires_data = pytest.mark.skipif(
    not DATA_AVAILABLE, reason="table regression dataset is not available"
)


def run_script(*args: str) -> subprocess.CompletedProcess[str]:
    env = dict(os.environ)
    env["PYTHONIOENCODING"] = "utf-8"
    return subprocess.run(
        [sys.executable, str(SCRIPT), *args],
        cwd=ROOT,
        capture_output=True,
        text=True,
        encoding="utf-8",
        env=env,
    )


@requires_data
def test_fast_tier_matches_baseline() -> None:
    result = run_script("--tier", "fast")
    assert result.returncode == 0, result.stdout + result.stderr
    assert "pass:" in result.stdout


@requires_data
def test_tampered_status_is_detected(tmp_path: Path) -> None:
    payload = json.loads(FIXTURE.read_text(encoding="utf-8"))
    changed = False
    for entry in payload["files"]:
        if entry.get("tier") == "fast" and entry.get("tables"):
            entry["tables"][0]["status"] = "definitely-wrong"
            changed = True
            break
    assert changed, "fixture has no fast table to tamper with"

    tampered = tmp_path / "expected.json"
    tampered.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    result = run_script("--tier", "fast", "--fixture", str(tampered))
    assert result.returncode == 1, result.stdout
    assert "table[0].status" in result.stdout
    assert "definitely-wrong" in result.stdout


def test_missing_dataset_is_skipped(tmp_path: Path) -> None:
    result = run_script("--dataset", str(tmp_path / "missing"), "--tier", "fast")
    assert result.returncode == 0, result.stderr
    assert "SKIP" in result.stdout


@requires_data
@pytest.mark.skipif(
    os.environ.get("KNOWMCP_TABLE_REGRESSION") != "1",
    reason="set KNOWMCP_TABLE_REGRESSION=1 to run the OCR slow tier",
)
def test_slow_tier_matches_baseline() -> None:
    result = run_script("--tier", "slow")
    assert result.returncode == 0, result.stdout + result.stderr
    assert "pass:" in result.stdout
