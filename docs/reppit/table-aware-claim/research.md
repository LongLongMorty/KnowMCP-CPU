# Research: Table-aware claim

> 只描述现状与实测，不含修改建议。

## 结论摘要

- 现有 facts 索引已经能按 `row_label` / `col_label` 模糊查询单元格，并返回 `value_text`、
  `value_num`、`unit`、`table_id`、`table_quality`、`chunk_id`、`page`。
- `facts` 表已有 `table_id` 列，但 `lookup_facts` 目前没有 `table_id` / `chunk_id` 过滤参数，
  只能按 collection、source、page 和行列标签过滤。
- `FactsService.lookup` 对 review/abstain 默认扣留 value；`include_review=True` 才返回值，
  `include_abstain=True` 才把 abstain facts 纳入候选。
- 当前 claim support 只看引用 chunk 的整段文本；它不知道 claim 对应哪一行/哪一列，
  因此真实表格评测出现“值在表里出现多次但行列不对”仍判 supported。
- 图片表（`kind=image` + `table_grid`）不会生成 facts；table-aware claim 只适用于
  `kind=table` 且有 facts 的 chunk。
- 实测 Markdown 表：4 个 facts、`table_id=markdown:table:0`；`lookup("营业收入","2025年")`
  与 `lookup("收入","2025")` 都能命中同一格。
- `value_num` 对 `12.3亿元` 这类中文单位是 `None`；比较不能只依赖 `value_num`。

## 关键文件与位置

| 关注点 | 文件:行号 | 说明 |
| --- | --- | --- |
| Facts 服务 | `src/knowmcp/services/facts.py:14` | `lookup(collection,row,col,source,page,limit,include_abstain,include_review)` |
| Facts 生成 | `src/knowmcp/vectorstore/facts.py:51` | `facts_from_chunk`；仅 `is_table_metadata` |
| Fact 字段 | `src/knowmcp/vectorstore/facts.py:23` | `table_id/row_index/row_label/col_index/col_label/value_text/value_num/unit` |
| SQLite lookup | `src/knowmcp/vectorstore/sqlite_store.py` | `lookup_facts`：FTS/LIKE + source/page + quality 扣留 |
| facts 表 | `src/knowmcp/db_schema.py` | 基础列 + `_facts_table_contract` 追加 `table_id/table_source/sheet/table_quality` |
| 表格契约 | `src/knowmcp/parsers/table_contract.py` | `kind=table`、`table_id`、`table_rows/columns/header` |
| claim 支持 | `src/knowmcp/claims.py` | 纯文本/数字/单位/方向/否定覆盖 |
| 审计服务 | `src/knowmcp/services/audit.py` | `_check` 取 chunk 文本；没有 facts 依赖 |
| App 装配 | `src/knowmcp/app.py` | `self.facts = FactsService(self.store)`；`self.audit = AnswerAuditService(...)` |
| MCP 工具 | `src/knowmcp/server.py` | `lookup_facts`、`submit_answer` |
| 真实评测 | `docs/reppit/claim-support/real-eval.md` | 2 个 wrong but supported、6 个 correct but raw unsupported |

## 数据流

```text
表 chunk (kind=table, table_id, header, rows)
  → facts_from_chunk -> facts 表 (row_label, col_label, value_text, table_id, ...)
  → lookup_facts(row,col,source,page) -> cell + quality
  → agent 组答案
  → submit_answer(claims=[{text,citations}])
  → 当前 claim support 只看 citation chunk 文本
```

当前没有“claim → table_id/row/col → cell”的路径；facts 索引与 claim support 是两条链路。

## 实测

Markdown 表：

```text
| 项目 | 2025年 | 2024年 |
| 营业收入 | 12.3亿元 | 10.1亿元 |
| 净利润 | 2.1亿元 | 1.8亿元 |
```

facts：

```text
table_id=markdown:table:0
row_label=营业收入 col_label=2025年 value_text=12.3亿元 value_num=None
row_label=营业收入 col_label=2024年 value_text=10.1亿元 value_num=None
...
```

查询：

```text
lookup("营业收入","2025年") -> 12.3亿元
lookup("营业收入","2025")  -> 12.3亿元
lookup("收入","2025年")    -> 12.3亿元   # 子串匹配
```

`value_num` 为 None 说明中文单位金额没有数值化；比较需要同时看 `value_text` 和单位，
或扩展数值解析，不能只用 `value_num`。

## 可复用的现有能力

- `FactsService.lookup`：行列标签匹配、review/abstain 扣留、citation 输出。
- `facts` 表的 `table_id` 列：可加过滤，不需要新表。
- `SearchResult.metadata` 有 `table_id` / `table_quality`，citation 已暴露 `table_id`。
- `claims.py` 的数字/单位/否定/方向工具可复用于 claim 值比较。
- `AnswerAuditService` 已有 store；可注入 `FactsService`，不需要新服务层。
- 现有 `submit_answer` 的 `claims` 是 `list[dict]`，可扩展 `table` 字段而不改工具签名。

## 测试与验证方式

- facts 查询：`pytest tests/test_facts.py tests/test_sqlite_store.py -q`
- claim/审计：`pytest tests/test_claims.py tests/test_answer_audit.py -q`
- 全量：`pytest -q --ignore=tests/test_index_interruption.py`（当前 609 passed / 4 skipped）
- 端到端：索引 Markdown/CSV 表 → `submit_answer` 带 table claim → supported/unsupported。

## 未确认事项 / 风险

- **API 形状**：table 字段是嵌套 `{table_id,row,col,value}` 还是平铺；table_id 是否可由
  citation 推断。
- **table_id 歧义**：一张表可能被拆成多个 chunk，但 table_id 相同；同一 table_id 下
  多个 chunk 的 facts 是否完整，需要确认。
- **模糊匹配**：`lookup_facts` 是子串匹配，`收入` 会命中 `营业收入`；对 claim 验证可能
  过宽，需要决定是否要求精确/唯一匹配。
- **多候选**：同一 row/col 可能匹配多行/多列；需要 `ambiguous_cell` 处理。
- **质量策略**：review/abstain/unknown 时 claim 应 supported/partial/unsupported，需要拍板。
- **值比较**：`12.3亿元` vs `123,000,000元` 需要单位换算；`value_num` 目前为 None。
- **图片表**：没有 facts；只能退回文本/表格质量策略。
- **旧索引**：旧 facts 可能没有 `table_id`/quality；需要 unknown 处理。
- **Qdrant**：facts 主要 SQLite；Qdrant store 的 `lookup_facts` 支持情况需确认。
- **真实评测**：31 题 fixture 没有 table 坐标字段；要重跑 table-aware 评测需从题目/表头
  生成 row/col，或人工补坐标。
- **Agent 行为**：不传 table 字段时，是否降级为 partial，还是继续词面 supported。
