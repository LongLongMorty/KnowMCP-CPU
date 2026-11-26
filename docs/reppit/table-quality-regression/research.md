# Research: 表格质量回归集

> 只描述现状与实测，不含修改建议。

## 结论摘要

- 表格质量策略（`ok/review/abstain/unknown`、图片永不为 `ok`、PDF 四信号、facts 扣留）
  已有 19 个单元测试，但全部使用**构造的 grid / 信号**。
- 真实语料（92 个文件）在 `data/multimodal_table_recognition/` 下，且 `data/` 被
  `.gitignore` 忽略；每次调整解析器后靠一次性脚本复验，结果只写在文档里。
- 没有一个可执行检查断言“真实文件 → 表格结构 → 质量状态”仍然正确。
- 解析级复验足够快：22 个原生 PDF 共 37 张表，**0.83 秒**（含 OCR 引擎构造，
  但没有页面触发 OCR）；图片/扫描件才是慢路径（10~28 秒/个）。
- 图片表的质量**不在解析结果里**：`ImageParser` 只写 `table_grid`，
  `quality_for_metadata()` 在读取时才派生 `table_quality`；回归必须调用同一函数。

## 已有保护

| 检查 | 位置 | 覆盖什么 | 缺什么 |
| --- | --- | --- | --- |
| 质量纯函数单测 | `tests/test_table_quality.py`（19 个） | 状态判定、reason、warning、facts 扣留 | 不经过真实文件 |
| 解析器单测 | `test_pdf_table_words.py`、`test_scan_table.py` 等 | 行合并、扫描行裁剪、Markdown 渲染 | 合成输入，不覆盖整份文件 |
| 答案值评测 | `scripts/table_bench_score.py` | 单元格答案值 | 不检查质量状态/结构 |
| Reader 行为评测 | `scripts/eval_table_quality_reader.py` | LLM 是否复核 | 需要模型调用，非确定性 |
| 文档记录 | `threshold-validation.md`、`plan.md` | 人工标注结果 | 不可执行 |

全量测试基线：`551 passed, 3 skipped`。

## 实测（2026-11-26）

解析方式：`ParserRegistry(ocr=build_ocr(OcrSettings()))`，只用库默认参数，
不读取用户 `.env`，不建索引、不加载 embedding。

| 范围 | 文件数 | 表格块 | 质量状态 | 耗时 |
| --- | --- | --- | --- | --- |
| 原生 PDF（001~077 中 22 个） | 22 | 37 | 7 `ok` / 30 `review` | 0.83s |
| 结构化 xlsx（`tests.xlsx`） | 1 | 23 | 23 `ok`（`structured_source`） | <0.1s |
| 扫描 PDF 002（2 页） | 1 | 2 | 2 `review`（`image_table_review_policy` + `empty_data_column`/`needs_review`） | 27.9s |
| 扫描 PDF 004（1 页） | 1 | 1 | 1 `review`（`image_table_review_policy`） | 22.6s |
| 图片 086 | 1 | 1 grid | `review`（派生） | 13.4s |
| 图片 022 | 1 | 1 grid | `review`（派生） | 13.7s |
| 图片 011 | 1 | 1 grid | `abstain`（confidence 0.173） | 17.7s |
| 图片 038 | 1 | 1 grid | `review`（派生） | 10.9s |
| 图片 084 | 1 | 1 grid | `abstain`（confidence 0.039） | 23.8s |

说明：

- 扫描 PDF 的“表格块”是解析块；建索引后 chunker 会按行拆成多个 chunk
  （002 为 6 个、004 为 4 个，见 `docs/reppit/scan-table/plan.md`）。
- 原生 PDF 的 37 张表与 `docs/reppit/table-quality/plan.md` Phase 14 的
  “7 `ok` / 30 `review`”一致。
- 006 当前为 6 `ok` + 2 `review`；065 为 1 `ok`。
- 011 与 084 都是 `abstain`；084 是化学目录图，耗时更高。

## 关键文件与位置

| 关注点 | 文件:行号 | 说明 |
| --- | --- | --- |
| 解析器注册表 | `src/knowmcp/parsers/__init__.py:49` | `ParserRegistry`；OCR 可选，默认参数与库一致 |
| 图片解析 | `src/knowmcp/parsers/image.py:41` | 有 grid 时只写 `table_grid`，不写 `table_quality` |
| 质量派生 | `src/knowmcp/table_quality.py:252` | `quality_for_metadata()`：已有质量优先，图片从 grid 派生 |
| 引用暴露 | `src/knowmcp/models.py:141` | citation 的 quality 使用同一派生函数 |
| 表格契约 | `src/knowmcp/parsers/table_contract.py:102` | `table_rows` 是半开区间 `[start, end)`；`table_columns` 是列数 |
| 质量记录 | `docs/reppit/table-quality/threshold-validation.md` | 65 张图盲测与 086 失效 |
| PDF 记录 | `docs/reppit/table-quality/plan.md` | Phase 12-14 的 7 `ok` / 30 `review` |
| 扫描记录 | `docs/reppit/scan-table/plan.md` | 002/004 重建与值核对 |

## 数据可用性

- `data/multimodal_table_recognition/files/`：92 个文件（22 原生 PDF、4 扫描 PDF、66 图片）。
- `data/multimodal_table_recognition/tests.xlsx`：909 行 × 7 列，位于 `files/` 之外。
- `files_manifest.json`：每个文件的 sha1、大小、页数、`source_type`。
- 整个 `data/` 目录被 gitignore；任何回归基线只能存**期望值**，源文件缺失时必须跳过。

## 未确认事项 / 风险

- OCR 输出可能随 RapidOCR/模型版本变化；图片/扫描件的文本快照会因此漂移。
- 解析级检查不覆盖 chunk 切分、`REVIEW_WARNING` 注入、facts 扣留、search citation；
  这些已有单测/集成测试。
- 质量状态是策略，不是准确率；回归只能保证“不悄悄改变”，不能证明“表格正确”。
- 快速层若包含所有原生 PDF，新增 PDF 可能把慢页面带进来；需用实测耗时守住 <5s。
- `ParserRegistry` 默认参数与 `IndexPipeline` 从 `Settings` 传入的参数可能分叉；
  回归固定用库默认值，不代表用户 `.env` 的配置。
