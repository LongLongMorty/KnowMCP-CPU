# Plan: 表格质量与证据降级

- 选定方案：B（统一 `table_quality` 契约；review 带标记返回，abstain 默认不返回）
- 状态：Phase 1-16 已完成（Phase 5 复核提示进入返回文本；Phase 6 facts 默认扣留未核对值；
  Phase 7 非图片表格质量信号；Phase 8 控制台展示质量；Phase 9 图片表区域定位；
  Phase 10 盲测后取消图片表 `ok`；Phase 11 无 grid 图片的质量状态；
  Phase 12 PDF 校准后取消 PDF `ok`；Phase 13 PDF 行合并修复；
  Phase 14 行合并修复后恢复保守 `ok`；Phase 15 表格原始证据复核；
  Phase 16 查询相关引文）

## 明确不做（Non-Goals）

- 不引入 ML/VLM/Table Transformer，不改 OCR 引擎/模型。
- 不为 024/026 写死规则或继续调 grid；它们只作为 regression case。
- 不改检索排序、embedding、rerank。
- 不自动重建旧索引；旧数据按 `unknown` 处理。
- 不做人工复核 UI/工作流；本轮只做机器可读的质量状态与证据降级。
- 不把图片 grid 渲染成 Markdown/facts；图片表仍以 OCR 文本为正文。
- 不为 Qdrant facts 做同等质量字段（facts 仍以 SQLite 为主）。
- 不把 `table_quality` 当成真实准确率；它只是风险提示。

## 契约

```json
"table_quality": {
  "status": "ok | review | abstain | unknown",
  "reasons": ["low_confidence", "low_row_density", "needs_review", "quality_signal_unavailable"],
  "confidence": 0.792,
  "strategy": "box",
  "coverage": 0.93,
  "row_density": 0.31,
  "source": "image_grid | pdf | docx | xlsx | html | csv | markdown | unknown"
}
```

- `ok`：可正常作为结构化证据。
- `review`：facts 仍返回，但带 `review_required=true`；agent 应核对原始片段/页面。
- `abstain`：facts 默认不返回；`search` 仍返回原始 chunk，citation 标记 abstain。
- `unknown`：该来源暂无质量信号；不得当作 `ok` 的保证。
- `review_required = status in {"review", "abstain"}`；`unknown` 不强制拦截，但 prompt 说明它不是可信保证。

## Phase 1：质量契约与纯函数

- [x] 1.1 新增 `src/knowmcp/table_quality.py`
  - `TABLE_QUALITY_STATUSES = ("ok", "review", "abstain", "unknown")`
  - `quality_from_grid(grid: dict) -> dict`：从 `table_grid` 的 `confidence/strategy/needs_review/row_density/coverage/n_rows/n_cols` 生成质量。
    - `abstain`：无 grid、`n_rows/n_cols<=0` 或 `confidence < 0.3`；
    - `review`：`needs_review` 或 `row_density < 0.35`；
    - `ok`：其余；
    - reasons 去重，包含 `low_confidence` / `low_row_density` / `needs_review`。
  - `unknown_quality(source: str) -> dict`：`status="unknown"`、`reasons=["quality_signal_unavailable"]`。
  - `quality_for_metadata(metadata: dict) -> dict | None`：
    - 已有 `table_quality` 直接返回；
    - `kind=image` 且有 `table_grid` → `quality_from_grid`；
    - `is_table_metadata(metadata)` → `unknown_quality(table_source)`；
    - 其他 block 返回 None。
  - `review_required(quality: dict | None) -> bool`。
  - 阈值（0.3/0.35）标记为 provisional；必须在新 blind set 上验证，不能拿 024/026 调参。
- [x] 1.2 `src/knowmcp/ocr/grid.py`：`TableGrid` 增加 `coverage: float = 1.0`，`to_dict()` 输出；`parse_grid()` 设置 `chosen.coverage = coverage`。
- [x] 1.3 新增 `tests/test_table_quality.py`
  - 图片 grid：ok / review（低 row_density）/ abstain（低 confidence）/ 无 grid。
  - 非图片 `kind=table` → unknown，source 正确。
  - 已有 `table_quality` 不被覆盖。
  - 非表格 block 返回 None。
- [x] 1.4 验证
  - `python -m pytest tests/test_table_quality.py tests/test_ocr_grid.py -q`
  - `ruff check src/knowmcp/table_quality.py src/knowmcp/ocr/grid.py tests/test_table_quality.py`

## Phase 2：metadata 与 citation 传播

- [x] 2.1 `src/knowmcp/indexing/pipeline.py`
  - `_assemble_work()` 在分块前调用 `quality_for_metadata(block.metadata)`；有值则写入 `block.metadata["table_quality"]`。
  - 覆盖 in-process 与 subprocess 两条路径（`_assemble_work` 是共同入口）。
- [x] 2.2 `src/knowmcp/models.py`
  - `citation.location` 增加 `table_quality`（从 metadata 读取；旧图片 chunk 可用 `table_grid` 现场推导）。
  - 不新增数据库列；SearchResult.metadata 仍保留完整质量。
- [x] 2.3 `src/knowmcp/config.py` + `docs/agent-prompt.md`
  - 增加规则：`citation.location.table_quality.status` 为 `review`/`abstain` 时，先 `read_context` 或原始页面核对；`unknown` 不等于可信保证。
  - `lookup_facts` 说明增加 `review_required`/`table_quality`。
- [x] 2.4 测试
  - `tests/test_context.py`：图片 metadata → citation 含 quality；普通 block 不含。
  - 手工：旧 chunk 只有 `table_grid`、没有 `table_quality` 时，citation 仍能推导。
- [x] 2.5 验证
  - `python -m pytest tests/test_context.py tests/test_ocr_grid.py tests/test_table_quality.py -q`

## Phase 3：facts 质量与默认降级

- [x] 3.1 `src/knowmcp/vectorstore/facts.py`
  - `Fact` 增加 `table_quality: dict | None`。
  - `facts_from_chunk()` 读取 `metadata.get("table_quality")`（旧数据为 None）。
- [x] 3.2 `src/knowmcp/db_schema.py`
  - `facts` 表 additive migration：新增 `table_quality TEXT`（JSON）。
  - 旧 facts 行保持 NULL → 视为 unknown。
- [x] 3.3 `src/knowmcp/vectorstore/sqlite_store.py`
  - `_replace_facts()` 写入 JSON。
  - `lookup_facts()` 返回 `table_quality` 和 `review_required`。
  - 默认过滤 `status="abstain"` 的 facts；新增 `include_abstain: bool = False` 参数供诊断。
  - 旧 facts（NULL）不过滤，返回 `table_quality=None` / `review_required=False`。
- [x] 3.4 `src/knowmcp/services/facts.py` + `src/knowmcp/server.py`
  - `FactsService.lookup(..., include_abstain=False)` 透传。
  - MCP `lookup_facts` 增加 `include_abstain` 参数和文档；返回 `review_required`。
- [x] 3.5 测试
  - `tests/test_facts.py`：quality 写入 Fact；abstain/review/unknown 状态。
  - `tests/test_sqlite_store.py`：facts schema 迁移、lookup_facts 默认过滤 abstain、`include_abstain=True` 返回、review_required 正确。
  - `tests/test_table_pipeline.py`：现有表格 facts 仍工作；citation 含 quality。
- [x] 3.6 验证
  - `python -m pytest tests/test_facts.py tests/test_sqlite_store.py tests/test_table_pipeline.py -q`

## Phase 4：文档与端到端

- [x] 4.1 更新 `docs/design.md`：表格质量契约、facts 默认降级、旧索引 unknown。
- [x] 4.2 更新 `readme.md`：`citation.location.table_quality`、`lookup_facts` 的 `review_required`/`include_abstain`、图片表默认复核口径。
- [x] 4.3 更新 `CHANGELOG.md`。
- [x] 4.4 端到端验证
  - 索引一张低置信度图片表，检查 `search.citation.location.table_quality`、`review_required`。
  - 索引一张 `kind=table`（PDF/Excel）检查 `status=unknown`、facts 仍返回。
  - 手工构造 review/abstain facts（或单测），确认默认过滤/标记。
- [x] 4.5 最终回归
  - `python -m pytest -q --ignore=tests/test_index_interruption.py`
  - `ruff check src tests`（本次改动文件；全仓既有未使用 import 不在本轮范围）
  - 把命令与输出写入「最终验证证据」。

## Phase 5：复核提示进入返回文本（实验驱动）

背景：受控对抗集显示，`table_quality` 只放 metadata 时 reader 正确 3/20；把同样的
提示放进返回文本后 20/20（McNemar p≈1.9e-6）。因此追加本阶段。

- [x] 5.1 `src/knowmcp/table_quality.py`：新增 `REVIEW_WARNING` 和
  `warning_for_quality()`，仅对 `review`/`abstain` 返回文本，`ok`/`unknown` 返回 None。
- [x] 5.2 `src/knowmcp/server.py`：新增 `_result_payload()`；`search` / `search_across`
  序列化结果时把警告前置到 `text`。
- [x] 5.3 测试
  - `tests/test_table_quality.py`：四种状态 + None。
  - `tests/test_server_transports.py`：review 结果文本带警告；ok 结果不变。
- [x] 5.4 文档：`docs/design.md`、`readme.md`、`CHANGELOG.md`。
- [x] 5.5 端到端验证
  - 索引 026.png，真实 `retrieval.search` + `_result_payload`：`status=review`，
    `text` 首行为 `REVIEW_WARNING`。
- [x] 5.6 回归：`494 passed, 3 skipped`；改动文件 ruff 全绿。

## Phase 6：facts 默认扣留未核对值

背景：facts-only 实验中，顶层 `warning` 仍有 9/10 直接引用错误值；只有把数字拿掉
才能确定性阻止误引用。

- [x] 6.1 `src/knowmcp/vectorstore/sqlite_store.py`：`lookup_facts(..., include_review=False)`；
  `review`/`abstain` fact 默认 `value=None`、`value_num=None`、`suppressed=true`。
- [x] 6.2 `src/knowmcp/services/facts.py`、`src/knowmcp/server.py`：透传 `include_review`，
  payload 顶部保留 `warning`。
- [x] 6.3 测试：`tests/test_sqlite_store.py` 覆盖默认扣留、`include_review=true`、
  `include_abstain=true`；`tests/test_server_transports.py` 覆盖 warning 置顶。
- [x] 6.4 文档：`docs/design.md`、`readme.md`、`CHANGELOG.md`、`docs/agent-prompt.md`。
- [x] 6.5 回归：`497 passed, 3 skipped`；改动文件 ruff 全绿。

## Phase 7：非图片表格质量信号

方案 A（分层 + PDF 启发式），详见 `non-image-quality.md`。

- [x] 7.1 `src/knowmcp/table_quality.py`：`STRUCTURED_TABLE_SOURCES`、
  `structured_quality()`、`quality_from_pdf_signals()`；`quality_for_metadata()`
  对结构化来源返回 `ok`。
- [x] 7.2 `src/knowmcp/parsers/table_contract.py`：`make_table_metadata()` 为
  CSV/TSV/Markdown/HTML/XLSX/XLS/DOCX 写入 `table_quality`。
- [x] 7.3 `src/knowmcp/parsers/pdf_table_words.py` + `document.py`：`PdfTable.quality_signals()`
  计算四项信号，原生 PDF 表格写入 `table_quality`。
- [x] 7.4 测试：结构化 `ok`、PDF 四项信号组合、citation/facts 传播。
- [x] 7.5 文档：`docs/design.md`、`readme.md`、`CHANGELOG.md`。
- [x] 7.6 真实语料抽检：006/007/008/058 + CSV，结果见 `non-image-quality.md`。
- [x] 7.7 回归：`500 passed, 3 skipped`；改动文件 ruff 全绿。

## Phase 8：控制台展示表格质量

- [x] 8.1 `src/knowmcp/webui.py`：新增 `qualityBadge()`、`labelText()`；
  `citationText()` 增加 `table_id` 与行列标签（各最多 3 个）。
- [x] 8.2 搜索结果与相邻上下文都显示 `表格需复核` / `表格不可用` 徽标，hover 显示 reasons。
- [x] 8.3 校验：`node --check` 通过；函数级断言覆盖 review/ok/abstain 与 citationText。
- [x] 8.4 文档：`docs/design.md`、`CHANGELOG.md`。

## Phase 9：图片表区域定位

- [x] 9.1 `src/knowmcp/ocr/grid.py`：`TableGrid` 增加 `bbox` / `image_size`；
  `parse_grid` 由 OCR 行框并集计算区域，并从原图读取尺寸。
- [x] 9.2 `src/knowmcp/parsers/image.py`：写入 metadata `table_bbox` / `image_size`。
- [x] 9.3 `src/knowmcp/models.py`：`citation.location` 暴露 `table_bbox` / `image_size`。
- [x] 9.4 `src/knowmcp/webui.py`：检索详情显示区域坐标与原图尺寸。
- [x] 9.5 端到端：026 得到 `table_bbox=[6.0, 4.0, 640.0, 327.0]`、
  `image_size=[650, 328]`，`search` 与 `read_context` 的 citation 均带出。
- [x] 9.6 回归：500 passed；改动文件 ruff 全绿；`node --check` 通过。

## Phase 10：阈值盲测与图片表取消 ok

- [x] 10.1 65 张未标注图重新索引，导出质量状态与 grid（`quality_blind/inventory.jsonl`）。
- [x] 10.2 样本：1 张 ok + 9 张高置信度 review + 3 张 abstain，逐张看图标注。
- [x] 10.3 结果：FN = 1/1；over-review = 3/9；abstain precision = 3/3。
- [x] 10.4 决策：图片表不再授予 `ok`（086 的列漂移无法用 `empty_data_column`
  或覆盖率信号捕获）。
- [x] 10.5 实现：`quality_from_grid` 去掉 ok 分支；新增 `empty_data_column` 诊断 reason；
  常量改为 `LOW_ROW_DENSITY`。
- [x] 10.6 重算：65 张图 `ok` 0 / `review` 49 / `abstain` 14，FN 归零。
- [x] 10.7 测试与文档：图片表永不为 ok；design/readme/CHANGELOG/threshold-validation。

## Phase 11：无 grid 图片的质量状态

- [x] 11.1 `src/knowmcp/parsers/image.py`：grid 无法恢复时，按 `looks_like_table(text)`
  区分 `abstain`（`no_grid`）与 `unknown`（`no_table_detected`）。
- [x] 11.2 `src/knowmcp/table_quality.py`：`unknown_quality()` 支持自定义 reason；
  旧图片 chunk 无 grid 时从 `None` 改为 `unknown`。
- [x] 11.3 测试：表格图 → `abstain`；非表格图 → `unknown`；旧 chunk → `unknown`。
- [x] 11.4 端到端：053/078 均得到 `abstain` + `no_grid`。
- [x] 11.5 文档：`docs/design.md`、`readme.md`、`CHANGELOG.md`。

## Phase 12：PDF 阈值校准与取消 ok

- [x] 12.1 12 个 PDF / 41 张原生表导出信号与裁剪图（`quality_pdf_blind/`）。
- [x] 12.2 抽检 7 张 `ok`：6 张存在行塌缩/文本拼接（077/060/063）。
- [x] 12.3 决策：PDF 一律 `review`，四信号只用于诊断 reason。
- [x] 12.4 实现：`quality_from_pdf_signals` 恒返回 `review` +
  `pdf_table_review_policy`。
- [x] 12.5 复算 41 张：全部 `review`。
- [x] 12.6 测试与文档：PDF 永不为 ok；design/readme/CHANGELOG/non-image-quality。

## Phase 13：PDF 表格行合并修复

- [x] 13.1 定位：`merge_wrapped` 用 `cell_gap`（词高中位数）作阈值，紧凑财报行距接近一个
  词高，相邻数据行被合并。
- [x] 13.2 实验：0.5× 阈值能拆行但破坏多行表头；改为“两行都含金额禁止合并”。
- [x] 13.3 实现：`merge_wrapped` 增加 `_row_has_amount` 守卫。
- [x] 13.4 测试：相邻金额行不合并；表头行仍合并。
- [x] 13.5 复测：077 恢复 33 行；060 t2 8→13 行、单格 118→38；长单元格表 ~9→2；
  006/058 不变。
- [x] 13.6 回归：507 passed；ruff 全绿。

## Phase 14：PDF 恢复保守 ok

- [x] 14.1 行合并修复后重新生成 37 张表的信号与裁剪图。
- [x] 14.2 标注候选：063 t5（旋转表）、060 t1（表头错位）、077 p2（表头吸进数据行）
  均不应为 ok。
- [x] 14.3 规则：四信号全满 + 表头 <= 24 字符且唯一 + 行数 >= 3 + fill_rate >= 0.8
  + 最长单元格 <= 80 字符。
- [x] 14.4 实现：`PdfTable.quality_signals` 增加 `header_max_chars` / `header_unique` /
  `max_cell_chars` / `n_rows`；`quality_from_pdf_signals` 保守 `ok`。
- [x] 14.5 复算：7 `ok` / 30 `review`（006 六张 + 065）。
- [x] 14.6 测试与文档：design/readme/CHANGELOG/threshold-validation/non-image-quality。

## Phase 15：表格原始证据复核

- [x] 15.1 `pdf_table_words.raw_lines()`：bbox 内原始词流按阅读顺序逐行输出。
- [x] 15.2 `document.py`：PDF 表写入 `table_raw`（≤6000 字符）、`table_bbox`、`page_size`。
- [x] 15.3 `models.py`：`citation.location` 暴露 `page_size`（`table_bbox` 已有）。
- [x] 15.4 `server.py`：新增 `read_table_source(collection, chunk_id)`，返回 parsed / raw /
  bbox / page_size / image_size / quality；图片表的 raw 回退为 OCR 文本。
- [x] 15.5 测试：`raw_lines` bbox 过滤与行序；payload 的 PDF 与图片两种路径。
- [x] 15.6 端到端：077 表返回 `parsed` Markdown 与 `raw` 原始词流，
  `table_bbox=[49.5,99.2,544.9,455.7]`、`page_size=[595.0,841.9]`。
- [x] 15.7 文档：design/readme/CHANGELOG/agent-prompt。

## Phase 16：查询相关引文（quote）

- [x] 16.1 新模块 `src/knowmcp/quotes.py`：`query_terms`（CJK 二元组）与 `select_quote`
  （句子/表格行为跨度，表头降权，长跨度按命中词裁剪）。
- [x] 16.2 `SearchResult` 增加 `quote/quote_start/quote_end`；`citation` 暴露
  `quote`/`quote_span`。
- [x] 16.3 `RetrievalService.search` / `search_many` 在预算截断后附加引文。
- [x] 16.4 测试：句子、表格行、无匹配、长跨度裁剪、citation 暴露。
- [x] 16.5 端到端：006 查询“应收账款 期末余额”，表格引文为完整行
  `| 单项计提坏账准备的应收账款 | 4,881,245.42 | ... |`，`text[start:end]` 与 quote 一致。
- [x] 16.6 已知限制：PDF 页文本的硬换行可能把句子截断（如“应收”/“账款”分行）。

## 偏差记录

| 时间 | 阶段 | 计划内容 | 实际做法 | 原因 |
| --- | --- | --- | --- | --- |
| 2026-11-24 | Phase 4 | 端到端验证 quality | 026 在 App 实际 OCR 下初版判 ok（0.875/0.375）；按用户决策改为“图片表默认 review”后判 review | 质量信号依赖 OCR 配置；用产品策略覆盖不稳定阈值 |

## 最终验证证据

> Test 阶段填写；命令和输出摘要照实记录。

| 时间 | 命令 | 结果 | 备注 |
| --- | --- | --- | --- |
| 2026-11-24 | `.\.venv\Scripts\python.exe -m pytest tests/test_table_quality.py tests/test_ocr_grid.py -q` | 23 passed | Phase 1 质量纯函数 + grid coverage |
| 2026-11-24 | `.\.venv\Scripts\python.exe -m ruff check src/knowmcp/table_quality.py src/knowmcp/ocr/grid.py tests/test_table_quality.py` | All checks passed | Phase 1 lint |
| 2026-11-24 | `.\.venv\Scripts\python.exe -m pytest tests/test_table_quality.py tests/test_context.py tests/test_table_pipeline.py tests/test_ocr_grid.py -q` | 38 passed | Phase 2 metadata/citation/prompt |
| 2026-11-24 | `.\.venv\Scripts\python.exe -m ruff check src/knowmcp/table_quality.py src/knowmcp/ocr/grid.py src/knowmcp/indexing/pipeline.py src/knowmcp/models.py src/knowmcp/config.py tests/test_table_quality.py tests/test_context.py tests/test_table_pipeline.py` | All checks passed | Phase 2 lint |
| 2026-11-24 | `.\.venv\Scripts\python.exe -m pytest tests/test_facts.py tests/test_db_schema.py tests/test_sqlite_store.py tests/test_table_pipeline.py -q` | 61 passed | Phase 3 facts 质量/迁移/降级 |
| 2026-11-24 | `.\.venv\Scripts\python.exe -m ruff check src/knowmcp/vectorstore/facts.py src/knowmcp/db_schema.py src/knowmcp/vectorstore/sqlite_store.py src/knowmcp/services/facts.py src/knowmcp/server.py tests/test_facts.py tests/test_db_schema.py tests/test_sqlite_store.py tests/test_table_pipeline.py` | All checks passed | Phase 3 lint |
| 2026-11-24 | `python <temp>/table_quality_e2e.py` | 026 citation quality: review / `image_table_review_policy` + `low_row_density`；CSV facts: unknown / review_required=false | Phase 4 端到端 |
| 2026-11-24 | `.\.venv\Scripts\python.exe -m pytest -q --ignore=tests/test_index_interruption.py` | 491 passed, 3 skipped | 最终全量（含 ONNX reranker） |
| 2026-11-24 | `$files = ...; ruff check @files` | All checks passed | 本次改动/新增 Python 文件 |
| 2026-11-24 | subagent A/B：`opencode/deepseek-v4.1-flash-free` 读 026 | A（review+核对提示）答 0；B（无 quality）答 insufficient | 单次采样，后续被 naive 重复采样推翻，不作为结论 |
| 2026-11-24 | subagent naive 重复采样 n=4/组（C: quality；D: 无 quality） | C: 0/0/insufficient/insufficient；D: 0/0/0/insufficient | quality 字段在 naive prompt 下不改变行为；026 无错误答案，不能区分字段效果 |
| 2026-11-24 | 受控对抗集 20 case × Q/N（`opencode-go/deepseek-v4.1-flash`） | N 错 20/20；Q 错 17/20；McNemar p=0.25 | 字段对 reader 无显著效果，按预注册规则转工具层强制 |
| 2026-11-25 | 受控对抗集 20 case × W（返回文本强制核对） | W 正确 20/20；W vs N p≈1.9e-6；W vs Q p≈1.5e-5 | 文本级强制有效，需落地到 search 返回 |
| 2026-11-25 | `.\.venv\Scripts\python.exe -m pytest tests/test_table_quality.py tests/test_server_transports.py tests/test_context.py -q` | 29 passed | Phase 5 单元/传输层 |
| 2026-11-25 | `python <temp>/warning_e2e.py`（索引 026 + 真实 search） | `status=review`，`text` 首行为 `REVIEW_WARNING` | Phase 5 端到端 |
| 2026-11-25 | `.\.venv\Scripts\python.exe -m pytest -q --ignore=tests/test_index_interruption.py` | 494 passed, 3 skipped | Phase 5 全量回归 |
| 2026-11-25 | `ruff check <changed+new py files>` | All checks passed | Phase 5 lint |
| 2026-11-25 | facts-only 10 case × N/F | N 引用错误 10/10；F 9/10 | 顶层 warning 对 facts 无效 |
| 2026-11-25 | facts+raw 5 case × R/RW | 两组均 5/5 正确 | 有原始证据时模型自己核对，warning 无增量 |
| 2026-11-25 | `pytest -q --ignore=tests/test_index_interruption.py` | 497 passed, 3 skipped | Phase 6（facts 默认扣留）全量 |
| 2026-11-25 | 真实语料抽检 006/007/008/058 + CSV | 006 9/9 ok；007 7 ok/4 review；008 5 ok/2 review；058 7/7 ok；CSV ok | Phase 7 非图片质量 |
| 2026-11-25 | `pytest -q --ignore=tests/test_index_interruption.py` | 500 passed, 3 skipped | Phase 7 全量 |
| 2026-11-25 | `node --check`（抽取 webui `<script>`）+ 函数级断言 | 通过；review/abstain 徽标与 citationText 均符合预期 | Phase 8 控制台 |
| 2026-11-25 | 026 端到端：索引 + search + read_context | `table_bbox=[6.0,4.0,640.0,327.0]`、`image_size=[650,328]`，两处 citation 均带出 | Phase 9 图片表区域 |
| 2026-11-25 | 65 张图盲测（1 ok + 9 review 边界 + 3 abstain） | FN=1/1（086 列漂移但 conf=1.0）；over-review 3/9；abstain 3/3 | Phase 10 阈值验证 |
| 2026-11-25 | 取消图片表 ok 后重算 65 张 | ok 0 / review 49 / abstain 14 | Phase 10 决策落地 |

- 未覆盖项：PDF/DOCX/Excel/HTML/CSV 的真实质量信号（本轮 unknown）；图片 grid→facts（本轮不做）；新 blind set（阈值验证后续做）。
- 手工观察：待 Test 阶段填写。

## 交接与阻塞信息

- 当前进度：Phase 1-7 全部完成；图片表默认 review；结构化来源标 ok；原生 PDF 按四信号判 ok/review；`search` 对 review/abstain 表格在返回文本前插入核对警告；`lookup_facts` 对 review/abstain 默认扣留 value，`include_review=true` 才返回；500 passed。
- 未决问题：PDF 质量阈值仍是 provisional（无通用标注集）；旧索引 PDF 表格仍为 unknown；图片表仍不生成 facts；`include_review=true` 属于调用方显式绕过，agent prompt 已禁止为拿数字而使用。
- 已尝试与报错摘要：`abstain` 原因码已补全；`models.py` 局部导入避免循环；pipeline import 排序已修；026 在 App 与评测环境的质量差异已用“默认 review”策略覆盖。
- 下一步：由用户决定是否提交；提交前先看 `git status`，不要混入 `docs/reppit` 过程文档（除非用户要求留档）。新增评测脚本 `scripts/eval_table_quality_reader.py`、`scripts/make_table_quality_adversarial.py` 可按需一并提交。
