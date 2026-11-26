# Proposal: 表格质量与证据降级

> 基于 `research.md`。目标：让系统在表格结构不可信时“明确承认”，并把风险沿 citation / facts / agent prompt 传到使用端，而不是继续追表格准确率。

## 方案对比

| 方案 | 做法 | 改动范围 | 优点 | 缺点 | 风险 |
| --- | --- | --- | --- | --- | --- |
| A：只暴露图片表质量 | 把图片 `table_grid` 的 `confidence/strategy/needs_review/row_density` 提升到 citation；facts 返回时附带 `review_required`；prompt 增加提示 | `models.py`、`server.py`/facts 返回、`docs/agent-prompt.md`、测试 | 改动最小、向后兼容；026 这类风险至少可见 | 只有图片表有质量；PDF/DOCX/Excel 仍是“无质量但可 facts”；图片表仍无 facts | 低 |
| B：统一 table_quality 契约（推荐） | 定义 `table_quality`（`ok/review/abstain/unknown` + reasons/confidence/strategy/coverage/row_density）；图片表来自 `table_grid`，其他格式先 `unknown`；citation、facts、prompt 全链路透传；review 的 facts 默认带标记，abstain 默认不返回 | `ocr/grid.py`、`parsers/image.py`、`parsers/table_contract.py`、`models.py`、`vectorstore/facts.py`、`db_schema.py`、`sqlite_store.py`、`server.py`、prompt/docs、测试 | 机器可读的“承认”；证据链完整；旧索引可回退 unknown；不依赖重型模型 | 需要 schema/API 变更；非图片格式质量仍是 unknown；review/abstain 语义需明确 | 中 |
| C：严格 abstain-first | 在 B 基础上，`lookup_facts` 默认只返回 `ok`；`review/unknown` 需显式 `include_review=True`；新增“查看原始表格证据”的读取路径 | B 的全部 + facts 查询参数/API、agent 工具、更多回归 | 最安全，错误表格不会静默进入答案 | 可能降低可用性和召回；agent 需要额外调用；旧客户端行为变化大 | 中高 |

## 方案 A：只暴露图片表质量

### 做法

1. 图片表：`ImageParser` 已有 `metadata["table_grid"]`，在 `SearchResult.citation.location` 增加 `table_quality` 子对象（从 `table_grid` 提取 confidence/strategy/needs_review/row_density）。
2. `lookup_facts` 返回的 citation 增加 `review_required`（图片表本来没有 facts，所以只影响未来/其他表）。
3. Agent prompt 增加一句：`table_quality.needs_review=true` 时先核对原文。
4. 不改 facts schema，不改图片表正文/grid 索引。

### 明确不做（A）

- 不为 PDF/DOCX/Excel/HTML/CSV 生成 quality。
- 不把图片 grid 渲染成 Markdown/facts。
- 不改变 `lookup_facts` 默认结果集。

### 适用判断

适合先让 026 类图片表“至少可见”，但不能解决“PDF/Excel facts 无质量”的根问题。

## 方案 B：统一 `table_quality` 契约（推荐）

### 契约

```json
"table_quality": {
  "status": "ok | review | abstain | unknown",
  "reasons": ["low_confidence", "low_row_density", "rule_box_disagree"],
  "confidence": 0.792,
  "strategy": "box",
  "coverage": 0.93,
  "row_density": 0.31,
  "source": "image_grid | pdf_table | docx_table | excel_table | unknown"
}
```

语义：

- `ok`：可以正常作为结构化证据使用。
- `review`：仍返回结构化结果，但必须带 `review_required=true` 和 reasons；agent 应核对原始片段/页面。
- `abstain`：结构化 facts 默认不返回；保留原始文本/页面证据，agent 只能引用原文或说明不确定。
- `unknown`：该来源暂无质量信号（PDF/DOCX/Excel/HTML/CSV 初始状态）；不得当作 `ok` 的保证。

### 做法

1. **质量来源**
   - 图片表：从 `table_grid.confidence/strategy/needs_review/row_density` 生成 `table_quality`。
   - 其他 `kind=table`：初始 `status="unknown"`，`source` 标明 pdf/docx/excel/html/csv/markdown；后续可逐步补 parser 质量信号。
   - 旧索引无字段：`unknown`，不伪造 `ok`。
2. **传播**
   - chunk metadata 写 `table_quality`；
   - `SearchResult.citation.location` 暴露 `table_quality`；
   - facts schema additive 增加 `table_quality`（JSON 或 status/reasons/confidence 列，二选一）；
   - `lookup_facts` 返回 `review_required`、`table_quality`。
3. **默认行为**
   - `review`：facts 仍返回，但带 `review_required=true`；prompt 要求核对。
   - `abstain`：`lookup_facts` 默认不返回；`search` 仍可返回原始 chunk，并标记 `table_quality`。
   - `unknown`：facts 返回，但 prompt 说明“无质量信号不等于可信”；不默认拦截。
4. **证据链**
   - `read_context` 继续返回原始片段；图片表正文仍是 OCR 文本，`table_grid` 作为质量/结构辅助；
   - citation 保留 source/page/table_id/row_labels/col_labels；
   - prompt 增加：`table_quality.status != "ok"` 时先核对原始片段，无法核对就明确说“不确定”。
5. **原因码（候选，需新 blind set 验证）**
   - `low_confidence`：confidence 低于阈值；
   - `low_row_density`：网格行数/OCR 文本带比例异常；
   - `rule_box_disagree`：rule/box 维度分歧；
   - `header_missing`：表头填充率低；
   - `merged_rows_suspected`：单 cell 文本行数明显多于网格行数。
   - **不能用 024/026 直接调阈值**；它们只能作为 regression case，需要新的 blind set。

### 明确不做（B）

- 不引入 ML/VLM/Table Transformer。
- 不为了 024/026 改 grid 算法；本轮只做质量/降级。
- 不改变检索排序；质量只作为过滤/提示字段。
- 不自动重建旧索引；旧数据为 `unknown`。
- 不为 Qdrant facts 做同等质量字段（facts 仍以 SQLite 为主）。
- 不把图片 grid 渲染成 Markdown/facts；图片表仍以 OCR 文本为正文（如后续需要，另开任务）。

## 方案 C：严格 abstain-first

### 做法

1. 实现 B 的 `table_quality`。
2. `lookup_facts` 默认只返回 `status=ok`；`review/unknown` 需要显式 `include_review=True`。
3. 新增/扩展 `read_table_source`（或 `read_context` 参数）返回原始表格文本/grid/来源，让 agent 在 `abstain` 时仍可核对。
4. Agent prompt 要求：没有 `ok` facts 时，只能基于原始证据回答或明确说“不确定”。

### 明确不做（C）

- 同 B 的 Non-Goals。
- 不保证旧客户端行为不变；需要版本/兼容策略。

### 适用判断

如果产品优先“绝不输出错误表格事实”，C 最合适；但会降低 facts 的可用性，且需要更多 API/客户端改动。

## 明确不做（Non-Goals）

> 三个方案共同遵守。

- 不引入重型深度学习/表格结构模型。
- 不替换 OCR 引擎或模型。
- 不为 024/026 写死规则或调阈值。
- 不改检索排序、embedding、rerank。
- 不自动重建旧索引。
- 不做人工复核 UI/工作流；本轮只做机器可读的质量状态与证据降级。
- 不把 `table_quality` 当成“真实准确率”；它只是风险提示。

## 推荐

- **推荐：方案 B。**
- 理由：
  1. 026 的问题不是“grid 再修一点”，而是“错了却标 ok”；B 把 `review/abstain` 变成契约，直接解决产品风险。
  2. 图片表已有 `table_grid` 质量信号，B 可以立即落地；其他格式先 `unknown`，不伪造质量。
  3. `citation`/`read_context`/`lookup_facts` 已有证据链，B 只增加字段和默认语义，不需要重做检索。
  4. C 的严格过滤会明显降低 facts 可用性，适合作为后续产品档位，而不是第一步。
- 明确不推荐：
  - A：只能覆盖图片表，PDF/Excel facts 仍然“无质量但确定”。
  - C：本轮 API/客户端改动过大，先做 B 再按客户需要升级。

## 待用户决策

- [ ] 选 A / B / C？
- [ ] `review` 的 facts 默认行为：返回并标记（B 推荐），还是默认不返回（C）？
- [ ] 非图片表格初始 `unknown` 是否接受？还是本轮就要给 PDF/DOCX/Excel 补质量信号？
- [ ] 图片表是否仍不生成 facts（B 推荐），还是同时把 grid 渲染成 Markdown/facts？
- [ ] 是否接受用新 blind set 验证 quality 阈值，不拿 024/026 调参？
