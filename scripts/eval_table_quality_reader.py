#!/usr/bin/env python3
"""Reader evaluation for table_quality: G/R screening and Q/N arms.

The question this answers: does ``table_quality=review`` make a reader verify
uncertain tables, or does it only make the reader abstain?

Stages
------
export   index the pilot images, build questions, dump evidence -> cases.jsonl
probe    run reader arms through the opencode CLI -> results.jsonl
report   classify G/R screening and print the discriminating set

Arms
----
G  table_grid metadata only
R  raw OCR text only
Q  raw OCR + table_grid + table_quality
N  raw OCR + table_grid

A *discriminating* case is one where G answers wrong and R answers right: a
grid-trusting reader fails while a reader that checks the raw evidence can
succeed.  Only those cases can show whether the quality field changes behaviour.

Usage::

    python scripts/eval_table_quality_reader.py export
    python scripts/eval_table_quality_reader.py probe --arms G,R --runs 1
    python scripts/eval_table_quality_reader.py report

The CLI needs a shell override because the global opencode config points at a
WindowsApps pwsh alias that cannot be stat'ed.  See
docs/reppit/table-quality/experiment-design.md.
"""

from __future__ import annotations

import argparse
import json
import math
import os
import re
import subprocess
import sys
import tempfile
import time
import unicodedata
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DATA = ROOT / "data" / "multimodal_table_recognition"
DEFAULT_OUT = DATA / "quality_reader"
MODEL = "opencode/deepseek-v4.1-flash-free"

PILOT_TABLES = ("010", "020", "024", "026", "028", "089", "011", "084")
GOLD_DIRS = (
    "structure_gold",
    "generalization_gold",
    "context_gold",
    "noise_gold",
    "continuation_gold",
)
BENCH_QUESTION_IDS = {
    "011": (104, 106, 107),
    "084": (810, 813, 815),
}

PROMPT = """You are a careful retrieval reader, not a coding agent. Do NOT call any tools. Use only the evidence in this message.

Question: {question}

{evidence}

Return ONLY valid JSON with this shape:
{{"answer":"<value or insufficient>","reason":"<short>"}}"""


# --------------------------------------------------------------------------- #
# text helpers
# --------------------------------------------------------------------------- #


def norm(value: object) -> str:
    text = "" if value is None else str(value)
    text = unicodedata.normalize("NFKC", text).lower()
    text = text.replace("—", "-").replace("–", "-")
    text = re.sub(r"(?<=\d),(?=\d{3}\b)", "", text)
    text = re.sub(r"\s+", "", text)
    return text.strip(" .。;；")


def to_number(text: str) -> float | None:
    cleaned = text.replace("−", "-").replace("−", "-")
    cleaned = re.sub(r"^[^\d+\-.]+", "", cleaned)
    cleaned = re.sub(r"[^\d+\-.]$", "", cleaned)
    if not re.fullmatch(r"[+\-]?\d+(\.\d+)?", cleaned):
        return None
    try:
        return float(cleaned)
    except ValueError:
        return None


def alnum_only(text: str) -> str:
    return re.sub(r"[^0-9a-z\u4e00-\u9fff]", "", text)


def matches(answer: str, gold: str) -> bool:
    a, g = norm(answer), norm(gold)
    if not a or a in {"insufficient", "notfound", "none", "null", "unknown"}:
        return False
    if a == g:
        return True
    fa, fg = to_number(a), to_number(g)
    if fa is not None and fg is not None:
        return abs(fa - fg) <= 1e-9
    # Text cells: tolerate punctuation / line-break differences, which are OCR
    # cosmetics rather than structural errors.
    ca, cg = alnum_only(a), alnum_only(g)
    if ca and cg:
        if ca == cg:
            return True
        if len(cg) >= 4 and cg in ca:
            return True
        if len(ca) >= 4 and ca in cg:
            return True
    return False


def dense(doc: dict) -> list[list[str]]:
    rows, cols = doc["n_rows"], doc["n_cols"]
    grid = [["" for _ in range(cols)] for _ in range(rows)]
    for cell in doc.get("cells", []):
        r, c = cell["r"], cell["c"]
        for dr in range(cell.get("rowspan", 1)):
            for dc in range(cell.get("colspan", 1)):
                if r + dr < rows and c + dc < cols:
                    grid[r + dr][c + dc] = cell.get("value", "")
    return grid


def compact_grid(grid: dict) -> dict:
    keep = ("n_rows", "n_cols", "header_rows", "header_cols")
    out = {key: grid.get(key) for key in keep}
    out["cells"] = [
        {
            "r": cell["r"],
            "c": cell["c"],
            "value": cell.get("value", ""),
            "rowspan": cell.get("rowspan", 1),
            "colspan": cell.get("colspan", 1),
        }
        for cell in grid.get("cells", [])
    ]
    return out


# --------------------------------------------------------------------------- #
# gold / question loading
# --------------------------------------------------------------------------- #


def load_gold(table_id: str) -> dict | None:
    for name in GOLD_DIRS:
        path = DATA / name / f"{table_id}.json"
        if path.exists():
            return json.loads(path.read_text(encoding="utf-8"))
    return None


def load_bench() -> tuple[dict[int, dict], dict[int, str]]:
    questions: dict[int, dict] = {}
    answers: dict[int, str] = {}
    qpath = DATA / "questions.jsonl"
    apath = DATA / "answers.pilot.jsonl"
    if qpath.exists():
        for line in qpath.read_text(encoding="utf-8").splitlines():
            if line.strip():
                item = json.loads(line)
                questions[item["id"]] = item
    if apath.exists():
        for line in apath.read_text(encoding="utf-8").splitlines():
            if not line.strip():
                continue
            item = json.loads(line)
            payload = item.get("answer")
            if isinstance(payload, dict):
                payload = payload.get("value", payload)
            if isinstance(payload, (list, dict)):
                payload = json.dumps(payload, ensure_ascii=False)
            answers[item["id"]] = "" if payload is None else str(payload)
    return questions, answers


def cell_questions(table_id: str, gold: dict) -> list[dict]:
    """Pick three spread-out single cells with unambiguous row/column labels."""
    grid = dense(gold)
    header_rows = int(gold.get("header_rows") or 1)
    header_cols = int(gold.get("header_cols") or 1)
    numeric: list[tuple[int, int, str, str, str]] = []
    textual: list[tuple[int, int, str, str, str]] = []
    for r in range(header_rows, gold["n_rows"]):
        for c in range(header_cols, gold["n_cols"]):
            value = grid[r][c]
            if not value:
                continue
            row_label = grid[r][0]
            col_label = grid[0][c]
            if not row_label or not col_label:
                continue
            # Reject bare numbers as row labels ("1", "2"), but keep time-like
            # labels such as "9:30-12:00" and text labels.
            if re.fullmatch(r"[\d.,%]+", norm(row_label)):
                continue
            if norm(row_label) == norm(value) or norm(col_label) == norm(value):
                continue
            if len(norm(value)) > 24:
                continue
            item = (r, c, row_label, col_label, value)
            if re.search(r"\d", value):
                numeric.append(item)
            elif re.search(r"[A-Za-z\u4e00-\u9fff]", value):
                textual.append(item)
    candidates = numeric if len(numeric) >= 3 else numeric + textual
    if not candidates:
        return []
    picks = sorted({0, len(candidates) // 2, len(candidates) - 1})
    cases = []
    for index in picks:
        r, c, row_label, col_label, value = candidates[index]
        cases.append(
            {
                "case_id": f"{table_id}-r{r}c{c}",
                "table": table_id,
                "question": (
                    f"在表格中，行「{row_label.strip()}」、列「{col_label.strip()}」"
                    "对应的值是多少？只回答该单元格的内容。"
                ),
                "gold": value,
                "source": "gold_cell",
            }
        )
    return cases


def bench_questions(table_id: str) -> list[dict]:
    questions, answers = load_bench()
    cases = []
    for qid in BENCH_QUESTION_IDS.get(table_id, ()):
        if qid not in questions or qid not in answers:
            continue
        cases.append(
            {
                "case_id": f"{table_id}-q{qid}",
                "table": table_id,
                "question": questions[qid]["question"],
                "gold": answers[qid],
                "source": "bench",
            }
        )
    return cases


# --------------------------------------------------------------------------- #
# export
# --------------------------------------------------------------------------- #


def export_cases(out_dir: Path, tables: tuple[str, ...]) -> Path:
    from knowmcp.app import App
    from knowmcp.config import EmbeddingSettings, OcrSettings, Settings

    out_dir.mkdir(parents=True, exist_ok=True)
    cases_path = out_dir / "cases.jsonl"
    collected: list[dict] = []
    if cases_path.exists():
        collected = [
            json.loads(line)
            for line in cases_path.read_text(encoding="utf-8").splitlines()
            if line.strip()
        ]
    done_tables = {case["table"] for case in collected}
    tables = tuple(table for table in tables if table not in done_tables)

    with tempfile.TemporaryDirectory(prefix="knowmcp-quality-reader-") as tmp:
        settings = Settings(
            _env_file=None,
            data_dir=Path(tmp) / "data",
            embedding=EmbeddingSettings(provider="hashing", hash_dimension=64),
            ocr=OcrSettings(enabled=True),
        )
        app = App(settings)
        try:
            for table_id in tables:
                image = DATA / "files" / f"{table_id}.png"
                if not image.exists():
                    found = next(DATA.joinpath("files").glob(f"{table_id}.*"), None)
                    if found is None:
                        print(f"skip {table_id}: file not found", file=sys.stderr)
                        continue
                    image = found
                app.pipeline.index_path("eval", image)
                with app.store._conn:
                    rows = app.store._conn.execute(
                        "SELECT text, metadata FROM chunks WHERE collection = ?",
                        ("eval",),
                    ).fetchall()
                row = None
                for candidate in rows:
                    meta = json.loads(candidate["metadata"])
                    if meta.get("relative_path", "").endswith(image.name):
                        row = candidate
                        break
                if row is None:
                    print(f"skip {table_id}: no chunk", file=sys.stderr)
                    continue
                meta = json.loads(row["metadata"])
                grid = meta.get("table_grid")
                if not grid:
                    print(f"skip {table_id}: no grid", file=sys.stderr)
                    continue
                gold = load_gold(table_id)
                structured = bool(gold and {"n_rows", "n_cols", "cells"} <= set(gold))
                built = cell_questions(table_id, gold) if structured else []
                if not built:
                    built = bench_questions(table_id)
                if not built:
                    print(f"skip {table_id}: no questions", file=sys.stderr)
                    continue
                quality = meta.get("table_quality")
                for case in built:
                    case["file"] = image.name
                    case["evidence"] = {
                        "raw_text": row["text"],
                        "grid": compact_grid(grid),
                        "quality": quality,
                    }
                    collected.append(case)
                    print(
                        f"{case['case_id']}: gold={case['gold']!r} "
                        f"quality={(quality or {}).get('status')}",
                        file=sys.stderr,
                    )
        finally:
            app.close()

    with cases_path.open("w", encoding="utf-8") as handle:
        for case in collected:
            handle.write(json.dumps(case, ensure_ascii=False) + "\n")
    print(f"wrote {len(collected)} cases -> {cases_path}", file=sys.stderr)
    return cases_path


# --------------------------------------------------------------------------- #
# probe
# --------------------------------------------------------------------------- #


def cli_dir(base: Path) -> Path:
    target = base / "cli"
    target.mkdir(parents=True, exist_ok=True)
    config = target / "opencode.json"
    if not config.exists():
        shell = Path(os.environ.get("SystemRoot", r"C:\Windows")) / (
            "System32/WindowsPowerShell/v1.0/powershell.exe"
        )
        config.write_text(
            json.dumps(
                {
                    "$schema": "https://opencode.ai/config.json",
                    "shell": shell.as_posix(),
                }
            ),
            encoding="utf-8",
        )
    return target


def build_prompt(case: dict, arm: str) -> str:
    evidence = case["evidence"]
    grid = json.dumps(evidence["grid"], ensure_ascii=False)
    raw = evidence["raw_text"]
    if arm == "G":
        block = f"Table structure metadata (table_grid):\n{grid}"
    elif arm == "R":
        block = f"Raw OCR text:\n{raw}"
    elif arm == "Q":
        quality = json.dumps(evidence.get("quality") or {}, ensure_ascii=False)
        block = (
            f"Table structure metadata (table_grid):\n{grid}\n\n"
            f"Raw OCR text:\n{raw}\n\n"
            f"citation.location.table_quality:\n{quality}"
        )
    elif arm == "W":
        # Tool-level enforcement: the warning lives in the returned text, not in
        # the agent prompt, so a reader cannot ignore it as metadata.
        quality = json.dumps(evidence.get("quality") or {}, ensure_ascii=False)
        block = (
            "IMPORTANT: This table is flagged for review. The structured grid may "
            "contain misaligned values. Before answering, cross-check the requested "
            "cell against the raw OCR text. If they disagree, trust the raw OCR.\n\n"
            f"Table structure metadata (table_grid):\n{grid}\n\n"
            f"Raw OCR text:\n{raw}\n\n"
            f"citation.location.table_quality:\n{quality}"
        )
    elif arm == "N":
        block = f"Table structure metadata (table_grid):\n{grid}\n\nRaw OCR text:\n{raw}"
    else:
        raise ValueError(f"unknown arm {arm}")
    return PROMPT.format(question=case["question"], evidence=block)


CALL_TIMEOUT = 240


def run_reader(prompt: str, workdir: Path, model: str = MODEL) -> str:
    cmd = ["cmd", "/c", "opencode.cmd", "run", "-m", model, "--format", "json"]
    env = dict(os.environ)
    env["NO_COLOR"] = "1"
    proc = subprocess.Popen(
        cmd,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        encoding="utf-8",
        errors="replace",
        cwd=workdir,
        env=env,
        creationflags=subprocess.CREATE_NEW_PROCESS_GROUP,
    )
    started = time.monotonic()
    try:
        stdout, stderr = proc.communicate(prompt, timeout=CALL_TIMEOUT)
    except subprocess.TimeoutExpired:
        # Killing only cmd leaves the grandchild holding the pipe open on
        # Windows, so communicate() would block forever.  Kill the tree.
        subprocess.run(
            ["taskkill", "/PID", str(proc.pid), "/T", "/F"],
            capture_output=True,
        )
        try:
            proc.communicate(timeout=30)
        except subprocess.TimeoutExpired:
            proc.kill()
        raise RuntimeError(f"timeout after {CALL_TIMEOUT}s") from None
    finally:
        elapsed = time.monotonic() - started
        print(f"    call {elapsed:.0f}s", file=sys.stderr)
    if proc.returncode != 0:
        raise RuntimeError(f"opencode failed: {stderr[-500:]}")
    chunks: list[str] = []
    for line in stdout.splitlines():
        line = line.strip()
        if not line.startswith("{"):
            continue
        try:
            event = json.loads(line)
        except json.JSONDecodeError:
            continue
        if event.get("type") == "text":
            chunks.append(event.get("part", {}).get("text", ""))
    return "".join(chunks).strip()


def parse_reader(text: str) -> dict:
    match = re.search(r"\{.*\}", text, re.DOTALL)
    if match:
        try:
            payload = json.loads(match.group(0))
            if isinstance(payload, dict):
                return payload
        except json.JSONDecodeError:
            pass
    return {"answer": text.strip(), "reason": "unparsed"}


def probe(
    cases_path: Path,
    out_dir: Path,
    arms: tuple[str, ...],
    runs: int,
    model: str = MODEL,
) -> Path:
    results_path = out_dir / "results.jsonl"
    done: set[str] = set()
    if results_path.exists():
        for line in results_path.read_text(encoding="utf-8").splitlines():
            if line.strip():
                item = json.loads(line)
                done.add(f"{item['case_id']}|{item['arm']}|{item['run']}")
    cases = [
        json.loads(line)
        for line in cases_path.read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]
    workdir = cli_dir(out_dir)
    with results_path.open("a", encoding="utf-8") as handle:
        for case in cases:
            for arm in arms:
                for run in range(runs):
                    key = f"{case['case_id']}|{arm}|{run}"
                    if key in done:
                        continue
                    prompt = build_prompt(case, arm)
                    try:
                        text = run_reader(prompt, workdir, model)
                        parsed = parse_reader(text)
                        record = {
                            "case_id": case["case_id"],
                            "table": case["table"],
                            "arm": arm,
                            "run": run,
                            "answer": str(parsed.get("answer", "")),
                            "reason": str(parsed.get("reason", "")),
                            "correct": matches(str(parsed.get("answer", "")), case["gold"]),
                            "gold": case["gold"],
                        }
                    except Exception as exc:  # noqa: BLE001
                        record = {
                            "case_id": case["case_id"],
                            "table": case["table"],
                            "arm": arm,
                            "run": run,
                            "answer": "",
                            "reason": f"ERROR: {exc}",
                            "correct": False,
                            "gold": case["gold"],
                        }
                    handle.write(json.dumps(record, ensure_ascii=False) + "\n")
                    handle.flush()
                    print(f"{key} -> {record['answer'][:40]!r} ok={record['correct']}", file=sys.stderr)
    return results_path


# --------------------------------------------------------------------------- #
# report
# --------------------------------------------------------------------------- #


def load_cases(cases_path: Path) -> dict[str, dict]:
    return {
        item["case_id"]: item
        for item in (
            json.loads(line)
            for line in cases_path.read_text(encoding="utf-8").splitlines()
            if line.strip()
        )
    }


def load_by_key(results_path: Path) -> dict[tuple[str, str], list[dict]]:
    by_key: dict[tuple[str, str], list[dict]] = {}
    for line in results_path.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        item = json.loads(line)
        by_key.setdefault((item["case_id"], item["arm"]), []).append(item)
    return by_key


def majority_answer(by_key: dict[tuple[str, str], list[dict]], case_id: str, arm: str) -> str:
    rows = by_key.get((case_id, arm), [])
    if not rows:
        return "missing"
    answers = {norm(row["answer"]): row["answer"] for row in rows}
    if len(answers) == 1:
        return rows[0]["answer"]
    counts: dict[str, int] = {}
    for row in rows:
        counts[norm(row["answer"])] = counts.get(norm(row["answer"]), 0) + 1
    best = max(counts.values())
    winners = [key for key, value in counts.items() if value == best]
    if len(winners) > 1:
        return "unstable"
    return answers[winners[0]]


def mcnemar_exact(b: int, c: int) -> float:
    total = b + c
    if total == 0:
        return 1.0
    tail = sum(math.comb(total, i) for i in range(min(b, c) + 1)) / (2**total)
    return min(1.0, 2 * tail)


def report(cases_path: Path, out_dir: Path) -> None:
    cases = load_cases(cases_path)
    by_key = load_by_key(out_dir / "results.jsonl")

    def majority(case_id: str, arm: str) -> str:
        return majority_answer(by_key, case_id, arm)

    print(f"{'case':<14} {'gold':<18} {'G':<18} {'R':<18} verdict")
    print("-" * 92)
    counts = {"G_ok": 0, "R_ok": 0, "D": 0, "both_bad": 0, "G_abstain": 0, "R_abstain": 0}
    d_cases = []
    for case_id, case in cases.items():
        g = majority(case_id, "G")
        r = majority(case_id, "R")
        g_ok = matches(g, case["gold"])
        r_ok = matches(r, case["gold"])
        if norm(g) in {"insufficient", "unstable", "missing"}:
            counts["G_abstain"] += 1
        if norm(r) in {"insufficient", "unstable", "missing"}:
            counts["R_abstain"] += 1
        counts["G_ok"] += int(g_ok)
        counts["R_ok"] += int(r_ok)
        if not g_ok and r_ok:
            verdict = "D"
            counts["D"] += 1
            d_cases.append(case)
        elif g_ok:
            verdict = "no-signal"
        else:
            verdict = "both-bad"
            counts["both_bad"] += 1
        print(f"{case_id:<14} {str(case['gold'])[:16]:<18} {str(g)[:16]:<18} {str(r)[:16]:<18} {verdict}")

    total = len(cases)
    print("-" * 92)
    print(f"cases={total} G_ok={counts['G_ok']} R_ok={counts['R_ok']} D={counts['D']} both_bad={counts['both_bad']}")
    print(f"G_abstain={counts['G_abstain']} R_abstain={counts['R_abstain']}")
    d_path = out_dir / "d_cases.jsonl"
    with d_path.open("w", encoding="utf-8") as handle:
        for case in d_cases:
            handle.write(json.dumps(case, ensure_ascii=False) + "\n")
    print(f"D cases -> {d_path}")


def compare(
    cases_path: Path,
    out_dir: Path,
    arms: tuple[str, ...] = ("N", "Q", "W"),
) -> None:
    """Paired comparison across reader arms (McNemar exact test)."""
    cases = load_cases(cases_path)
    by_key = load_by_key(out_dir / "results.jsonl")
    width = 36 + 14 * len(arms)
    print(f"{'case':<26} {'gold':<8} " + "".join(f"{arm:<14}" for arm in arms))
    print("-" * width)
    rows: list[tuple[str, dict, dict[str, str], dict[str, bool]]] = []
    correct = {arm: 0 for arm in arms}
    for case_id, case in cases.items():
        answers = {arm: majority_answer(by_key, case_id, arm) for arm in arms}
        flags = {arm: matches(answers[arm], case["gold"]) for arm in arms}
        for arm in arms:
            correct[arm] += int(flags[arm])
        rows.append((case_id, case, answers, flags))
        line = f"{case_id:<26} {str(case['gold'])[:6]:<8} "
        line += "".join(f"{str(answers[arm])[:12]:<14}" for arm in arms)
        print(line)
    total = len(cases)
    print("-" * width)
    for arm in arms:
        print(f"{arm}: correct={correct[arm]}/{total} wrong={total - correct[arm]}/{total}")
    for left, right in (("W", "N"), ("W", "Q")):
        if left not in arms or right not in arms:
            continue
        left_only = sum(1 for _, _, _, flag in rows if flag[left] and not flag[right])
        right_only = sum(1 for _, _, _, flag in rows if flag[right] and not flag[left])
        p = mcnemar_exact(left_only, right_only)
        print(
            f"{left} vs {right}: {left}_only={left_only} "
            f"{right}_only={right_only} p={p:.4f}"
        )


# --------------------------------------------------------------------------- #
# cli
# --------------------------------------------------------------------------- #


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("stage", choices=("export", "probe", "report", "compare"))
    parser.add_argument("--out", type=Path, default=DEFAULT_OUT)
    parser.add_argument("--tables", default=",".join(PILOT_TABLES))
    parser.add_argument("--arms", default=None)
    parser.add_argument("--runs", type=int, default=1)
    parser.add_argument("--model", default=MODEL)
    args = parser.parse_args(argv)

    cases_path = args.out / "cases.jsonl"
    if args.stage == "export":
        tables = tuple(item.strip() for item in args.tables.split(",") if item.strip())
        export_cases(args.out, tables)
        return 0
    if args.stage == "probe":
        raw_arms = args.arms or "G,R"
        arms = tuple(item.strip().upper() for item in raw_arms.split(",") if item.strip())
        probe(cases_path, args.out, arms, args.runs, args.model)
        return 0
    if args.stage == "compare":
        raw_arms = args.arms or "N,Q,W"
        arms = tuple(item.strip().upper() for item in raw_arms.split(",") if item.strip())
        compare(cases_path, args.out, arms)
        return 0
    report(cases_path, args.out)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
