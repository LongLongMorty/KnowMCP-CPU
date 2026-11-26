# Plan: 表格质量回归集

> 基于 `proposal.md` 方案 A；slow 层 6 个文件；两层都比整表文本哈希。

- 选定方案：A（解析级黄金快照）
- 状态：Phase 1-5 完成，已提交
- 关联：`research.md`、`proposal.md`

## 明确不做（Non-Goals）

- 不调整质量阈值、解析行为、chunk 切分或返回文本。
- 不建索引、不加载 embedding、不调用 LLM。
- 不断言 warning 注入、facts 扣留、citation（已有单测/集成测试）。
- 不覆盖全部 66 张图，不做准确率评测。
- 不复制源文件进仓库。

## Phase 1：回归脚本核心

- [x] 1.1 新建 `scripts/table_quality_regression.py`：
  - 数据根默认 `data/multimodal_table_recognition`；fixture 默认
    `tests/fixtures/table_quality/expected.json`；
  - `ParserRegistry(ocr=build_ocr(OcrSettings()))`，只用库默认参数；
  - 表格块识别：`is_table_metadata(metadata)` 或 `isinstance(metadata["table_grid"], dict)`；
  - 质量：`quality_for_metadata(metadata)`（与 citation 同一路径）；
  - 签名：`page`、`source`（`table_source`，图片为 `image`）、`status`、
    `reasons`（排序）、`quality_source`、`rows`、`cols`、`header_rows`、
    `header`（PDF/结构化；图片为 `null`）、`text_sha1`；
  - 行列来源：有 `table_grid` 用 `n_rows/n_cols/header_rows`；否则
    `rows = table_rows[1] - table_rows[0]`、`cols = table_columns`、
    `header_rows = table_header_rows`；
  - 文件级：`path`、`sha1`、`tier`、`source_type`、`tables[]`；
  - CLI：`--tier {fast,slow,all}`（默认 fast）、`--update`、`--json`、`--dump PATH`、
    `--dataset`、`--fixture`；
  - `--update` 只重写所选层并保留另一层；缺失的源文件保留旧条目并告警；
  - 数据集不存在：打印 `SKIP`，退出 0；源文件 sha1 不符、字段差异：退出 1；
  - fixture 缺失且未 `--update`：明确报错。
- [x] 1.2 文件选择：fast = manifest 中全部 `native_pdf` + `tests.xlsx`；
  slow = `files/002.pdf`、`files/004.pdf`、`files/011.jpg`、`files/022.png`、
  `files/038.png`、`files/086.png`。
- [x] 1.3 手工验证：
  - `python scripts/table_quality_regression.py --help`
  - `python scripts/table_quality_regression.py --dump files/006.pdf`
  - `python scripts/table_quality_regression.py --dataset <empty-dir> --tier fast`
    应输出 `SKIP` 并退出 0。
  - 验证：上述命令的实际输出。

## Phase 2：fast 基线

- [x] 2.1 `python scripts/table_quality_regression.py --tier fast --update`
  生成 fixture（22 个原生 PDF + `tests.xlsx`）。
- [x] 2.2 检查基线分布：
  - 37 张 PDF 表：7 `ok` / 30 `review`；
  - 23 个 xlsx 表：全部 `ok`（`structured_source`）；
  - 文件数与 manifest 的 `native_pdf` 数一致（22）。
  - 验证：`--json` 输出 + 人工核对。
- [x] 2.3 `python scripts/table_quality_regression.py --tier fast` 应 PASS。
- [x] 2.4 故意篡改 fixture 中一个 `status`，确认脚本退出 1 并指出字段；
  还原后再次 PASS（最终由 Phase 4 的 pytest 固化）。
  - 验证：命令输出（exit code + diff 行）。

## Phase 3：slow 基线

- [x] 3.1 `python scripts/table_quality_regression.py --tier slow --update`
  （实际约 2 分钟）。
- [x] 3.2 检查 6 个文件、7 张表的期望：
  - 002：2 张 `review`，文本含 `168,038,519.79` 等金额；
  - 004：1 张 `review`，文本含现金流金额；
  - 011：`abstain`（confidence 0.173）；
  - 022、038、086：`review`（086 不得为 `ok`）。
  - 验证：`--json` 输出 + 人工核对。
- [x] 3.3 连续运行两次 `--tier slow`，确认 OCR 输出确定、两次 PASS。
  - 验证：两次退出码与输出。
- [x] 3.4 `--tier all` 应同时通过 fast + slow。
  - 验证：命令输出。

## Phase 4：pytest 包装

- [x] 4.1 新建 `tests/test_table_quality_regression.py`：
  - `test_fast_tier_matches_baseline`：数据集存在则运行脚本，失败时附带 stdout；
  - `test_tampered_status_is_detected`：复制 fixture 到 tmp，改一个 `status`，
    期望退出 1 且输出含 `status`；
  - `test_missing_dataset_is_skipped`：传空 `--dataset`，期望退出 0 且输出 `SKIP`；
  - `test_slow_tier_matches_baseline`：仅 `KNOWMCP_TABLE_REGRESSION=1` 时运行；
  - 数据集/ fixture 缺失时 `pytest.skip`；
  - 子进程设置 `PYTHONIOENCODING=utf-8`，避免 Windows 中文输出乱码。
- [x] 4.2 验证：
  - `pytest tests/test_table_quality_regression.py -q`：fast 通过、slow skipped；
  - `$env:KNOWMCP_TABLE_REGRESSION="1"; pytest tests/test_table_quality_regression.py -q`：
    全部通过（约 2 分钟）。

## Phase 5：文档与全量回归

- [x] 5.1 `docs/design.md` 第 11 节增加一条：真实语料回归脚本、fast/slow 分层、
  `KNOWMCP_TABLE_REGRESSION=1`、`--update` 的审查要求。
- [x] 5.2 `CHANGELOG.md` Unreleased/Added 增加一行（开发工具，简述用途）。
- [x] 5.3 回写本计划「偏差记录」「最终验证证据」「交接信息」。
- [x] 5.4 全量：`.\\.venv\\Scripts\\python.exe -m pytest -q --ignore=tests/test_index_interruption.py`
- [x] 5.5 lint：`.\\.venv\\Scripts\\python.exe -m ruff check scripts/table_quality_regression.py tests/test_table_quality_regression.py`
- [x] 5.6 `git status` 检查；提交/推送需用户确认。

## 偏差记录

| 时间 | 阶段 | 计划内容 | 实际做法 | 原因 |
| --- | --- | --- | --- | --- |
|  |  |  |  |  |

## 最终验证证据

| 时间 | 命令 | 结果 | 备注 |
| --- | --- | --- | --- |
| 2026-11-26 | `python scripts/table_quality_regression.py --help` / `--dump files/006.pdf` | 帮助与签名输出正常 | Phase 1 |
| 2026-11-26 | `--dataset <empty> --tier fast` | `SKIP`，exit 0 | Phase 1 |
| 2026-11-26 | `--tier fast --update` | 23 files / 60 tables（22 PDF + xlsx） | Phase 2 |
| 2026-11-26 | `--tier fast` | pass: 23 files, 60 tables, 0 failed | Phase 2 |
| 2026-11-26 | 基线分布复核 | PDF 37 表：7 `ok` / 30 `review`；xlsx 23 表全 `ok`；fixture 38 KB | Phase 2 |
| 2026-11-26 | 篡改一个 `status` 后 `--tier fast --fixture <tmp>` | exit 1，输出 `table[0].status: expected 'definitely-wrong', got 'ok'` | Phase 2 |
| 2026-11-26 | `--tier slow --update` | 6 files / 7 tables，共 29 files / 67 tables | Phase 3 |
| 2026-11-26 | slow 基线复核 | 002/004 `review`（金额与源一致，004 有 `1,37,152,220.49` 可疑数字）；011 `abstain`；022/038/086 `review`，086 非 `ok` | Phase 3 |
| 2026-11-26 | `--tier slow` 连续两次 | 两次均 pass: 6 files, 7 tables，OCR 输出确定 | Phase 3 |
| 2026-11-26 | `--tier all` | pass: 29 files, 67 tables, 0 failed | Phase 3 |
| 2026-11-26 | `pytest tests/test_table_quality_regression.py -q` | 3 passed, 1 skipped（slow 未开启） | Phase 4 |
| 2026-11-26 | `KNOWMCP_TABLE_REGRESSION=1 pytest tests/test_table_quality_regression.py -q` | 4 passed in 121.76s | Phase 4 |
| 2026-11-26 | `pytest -q --ignore=tests/test_index_interruption.py` | 554 passed, 4 skipped | Phase 5 |
| 2026-11-26 | `ruff check scripts/table_quality_regression.py tests/test_table_quality_regression.py` | All checks passed | Phase 5 |

- 未覆盖项：chunk 切分、`REVIEW_WARNING` 注入、facts 扣留、search citation 仍由既有单测/
  集成测试覆盖；slow 层只有 6 个代表样本，不是 66 张图全量；fast 层固定用
  `ParserRegistry` 库默认参数，不读取用户 `.env` 或 `IndexPipeline` 的配置分叉。
- 手工观察：002/004 的扫描表金额与源一致；004 文本出现 `1,37,152,220.49`
  （疑似 OCR 丢位），因该表为 `review` 且回归只保证稳定，本轮未修；086 仍为 `review`，
  未回到 `ok`；011 为 `abstain`（confidence 0.173）。

## 交接与阻塞信息

- 当前进度：Phase 1-5 完成，基线已生成并验证，改动已提交。
- 未决问题：004 的 `1,37,152,220.49` 是否需要单独排查 OCR 数字丢位；若要覆盖更多图片，
  需增加 slow 样本并接受每张 10~24 秒的 OCR 成本。
- 下一步：确认提交信息后提交并推送；后续解析器/阈值改动先跑
  `python scripts/table_quality_regression.py --tier all`，审查 diff 后再 `--update`。
