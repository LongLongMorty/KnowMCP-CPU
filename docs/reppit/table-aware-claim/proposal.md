# Proposal: Table-aware claim

> 基于 `research.md` 与真实表格评测的结论：纯文本 claim support 无法验证行列关系。

## 方案对比

| 方案 | 做法 | 改动范围 | 优点 | 缺点 | 风险 |
| --- | --- | --- | --- | --- | --- |
| **A. 显式 table claim（推荐）** | claim 增加 `table: {table_id?, row, col, value?}`；用 facts 精确取单元格并比对值与质量 | `claims.py`、`services/audit.py`、`services/facts.py`、`sqlite_store.py`、`server.py`、agent prompt、测试 | 真正验证行列；复用 facts；可解释 | agent 必须提供坐标；图片表无 facts | 中 |
| B. 自动推断坐标 | 从 claim 文本/表头推断 row/col，不改 agent 协议 | `claims.py`、`table_context.py` | 无 API 变更 | 子串/多候选/改写很容易错；不可解释 | 高 |
| C. 仅质量门控 | 引用表是 review/abstain 就降级，不验证单元格 | `claims.py`/`audit.py` | 改动小 | 不解决行列；wrong 297 仍 supported | 低（但无效） |

## 明确不做（Non-Goals）

- 不做图片表 facts（图片表没有 `kind=table` facts；本轮仍走文本/质量策略）。
- 不做自动表格解析、跨表 join、复杂计算。
- 不要求所有 claim 都有 table 字段；非表格 claim 继续走现有 `lexical_numeric_v2`。
- 不改 `lookup_facts` 的默认扣留策略；table claim 内部用 `include_review/include_abstain`
  取原始值做比对，但输出仍按质量降级。
- 不做单位换算引擎；先支持文本相等 + 数字/单位归一，复杂换算保守 partial。
- 不做 UI；不改审计保留策略。

## 推荐

- **推荐 A**，并加一条安全 fallback：
  - 引用是 table chunk 但 claim 没给 `table` 坐标 → `partial/unverified_cell`，
    不再用整段文本把它判 supported；
  - 非 table claim → 现有词面 checker。
- 理由：
  - 真实评测里 2 个 wrong but supported 都源于“值在表里出现多次”；只有 cell 坐标能解决；
  - facts 已经有 `table_id/row_label/col_label/value/quality`，不需要新表；
  - A 的失败可解释（cell_not_found / ambiguous_cell / value_mismatch / table_quality），
    比继续调阈值强。
- **不推荐 B**：自动推断坐标在中文表头/合并单元格/改写上不可靠。
- **不推荐 C**：只降级不验证，仍然无法回答“这个值属于这一行这一列吗”。

## A 的设计要点

### 1. Claim 结构

`submit_answer(..., claims=[...])` 的 claim 增加可选：

```json
{
  "text": "2025年营业收入为 12.3 亿元。",
  "citations": ["table-chunk-id"],
  "table": {
    "table_id": "markdown:table:0",
    "row": "营业收入",
    "col": "2025年",
    "value": "12.3亿元"
  }
}
```

- `table_id` 可省略：如果 citations 里恰好一个 table chunk，就取它的 metadata `table_id`；
  多个 table chunk 时要求显式给出，否则 `partial/ambiguous_table`。
- `row` / `col` 必填（table 块存在时）。
- `value` 可省略：从 `text` 提取数字/单位；若提取不到，用文本包含关系比对。
- 非 table claim 不带 `table`，行为不变。

### 2. Facts 查询

- `FactsService.lookup` / `SqliteVectorStore.lookup_facts` 增加可选 `table_id` 过滤；
  `lookup_facts` MCP 工具也暴露 `table_id`（向后兼容）。
- table claim 内部调用：

```python
facts.lookup(
    collection, row, col,
    table_id=table_id,
    include_abstain=True,
    include_review=True,
    limit=20,
)
```

- 默认扣留策略不变；这里是验证器内部取原始值。

### 3. 单元格判定

- 0 个 fact → `unsupported/cell_not_found`。
- >1 个 fact：
  - 值/单位全部相同 → 视为同一格，继续；
  - 值不同 → `partial/ambiguous_cell`，返回候选。
- 1 个 fact：
  - 质量 `ok` 且值与 claim 匹配 → `supported`；
  - 质量 `review` → `partial/table_quality_review`；
  - 质量 `abstain` → `unsupported/table_quality_abstain`；
  - 质量 `unknown`/None → `partial/table_quality_unknown`；
  - 值不匹配 → `unsupported/cell_value_mismatch`。

### 4. 值比较

- 优先 `table.value`；否则从 claim 文本提取数字/单位/文本。
- 文本：NFKC + 空白折叠 + casefold 后，相等或 containment（与现有 quote 归一一致）。
- 数字：复用 `claims.extract_numbers`；比较 `Decimal` 值。
- 单位：复用 `claims.extract_number_units`；单位冲突 → `unit_mismatch`。
- 中文单位金额（如 `12.3亿元`）：`value_num` 可能为 None，先用 `value_text` 比较；
  无法确认数值等价 → `partial/value_unverified`，不强行判 supported。

### 5. 输出

claim 结果增加：

```json
"table_check": {
  "status": "matched | cell_not_found | ambiguous_cell | value_mismatch | quality_review | ...",
  "table_id": "...",
  "row": "...",
  "col": "...",
  "value": "...",
  "unit": "...",
  "table_quality": {"status": "ok"},
  "source_path": "...",
  "page": 1,
  "chunk_id": "..."
}
```

- `support.status` 仍用 `supported/partial/unsupported/unchecked`；
- `reason` 用 `cell_not_found`/`ambiguous_cell`/`cell_value_mismatch`/`table_quality_review` 等；
- 顶层 `warning` 逻辑不变。

### 6. 安全 fallback

- citations 中有 table chunk 但 claim 没有 `table` 坐标：
  - `partial/unverified_cell`，并在 warning 里提示“表格 claim 需要 row/col”；
  - 不再让整段文本覆盖判 supported。
- 非 table chunk：保持 `lexical_numeric_v2`，不回归。
- 图片表：没有 facts；`partial/table_facts_unavailable`。

### 7. 测试与验证

- `tests/test_facts.py` / `tests/test_sqlite_store.py`：`table_id` 过滤。
- `tests/test_table_claim.py`：匹配、值错、单位错、review/abstain/unknown、0/多候选、
  table_id 推断、无坐标 fallback。
- `tests/test_answer_audit.py`：Markdown 表端到端；table claim supported/unsupported；
  旧非表格 claim 不回归。
- 真实表格 31 题：从题目“行/列”标签构造 table claim，复测 2 个 wrong but supported
  是否被 `cell_value_mismatch` 拦住；作为后续验证（不要求本轮全量完成）。
- 全量 + ruff。

## 待用户决策

- [ ] 选 A / B / C？（建议 A）
- [ ] 质量策略：`review → partial`、`abstain → unsupported`、`unknown → partial` 是否认可？
- [ ] 表格 citation 但没给 row/col 时：降为 `partial/unverified_cell`（建议）还是继续词面
  `supported`？
- [ ] `table_id` 是否允许从单一 table citation 推断？（建议允许）
