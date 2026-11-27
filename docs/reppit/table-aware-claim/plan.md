# Plan: Table-aware claim

> 基于 `proposal.md` 方案 A；质量严格分级；table citation 无坐标降为 partial；
> table_id 可从单一 table citation 推断。

- 选定方案：A（显式 table claim）
- 状态：Phase 1-4 完成（4.4 可选未做），已提交

## 明确不做（Non-Goals）

- 不做图片表 facts；图片表仍走文本/质量策略。
- 不做自动推断 row/col（B）；不做复杂跨表/计算。
- 不要求所有 claim 带 table 字段；非表格 claim 保持 `lexical_numeric_v2`。
- 不改 `lookup_facts` 默认扣留策略；验证器内部才用 `include_review/include_abstain`。
- 不做单位换算引擎；中文单位金额无法确认时保守 partial。
- 不做 UI、审计保留策略、Web 详情页。

## Phase 1：facts 按 table_id 查询

- [x] 1.1 `src/knowmcp/vectorstore/sqlite_store.py`：`lookup_facts` 增加可选
  `table_id: str | None = None`，SQL 加 `f.table_id = ?`；保持 source/page/quality 逻辑。
- [x] 1.2 `src/knowmcp/services/facts.py`：`lookup` 透传 `table_id`。
- [x] 1.3 `src/knowmcp/server.py`：`lookup_facts` 工具增加可选 `table_id` 参数与文档。
- [x] 1.4 测试：`tests/test_facts.py` / `tests/test_sqlite_store.py`
  - 同一 collection 两套表，按 table_id 只返回目标表；
  - 不传 table_id 行为不变；
  - review/abstain 扣留逻辑不回归。
  - 验证：`pytest tests/test_facts.py tests/test_sqlite_store.py -q`。

## Phase 2：table claim 纯函数

- [x] 2.1 新建 `src/knowmcp/table_claims.py`：
  - `TableClaim(table_id: str|None, row: str, col: str, value: str|None)`
  - `TableCell(table_id, row_label, col_label, value_text, value_num, unit,
    table_quality, chunk_id, source_path, page)`
  - `assess_table_claim(claim_text, table_claim, cells) -> dict`：
    - 0 cells → `unsupported/cell_not_found`；
    - 多 cells 且值不同 → `partial/ambiguous_cell`；值相同视为同一格；
    - 值比较：优先 `table.value`；否则 claim 文本包含 cell.value_text（NFKC/空白/casefold）；
      数字用 `claims.extract_numbers`；单位用 `claims.extract_number_units`；
    - 质量：`ok` + 匹配 → `supported`；`review` → `partial/table_quality_review`；
      `abstain` → `unsupported/table_quality_abstain`；`unknown/None` →
      `partial/table_quality_unknown`；值不匹配 → `unsupported/cell_value_mismatch`；
    - 返回 `status/coverage/numbers_ok/missing_*` + `table_check`（cell/quality/source/page）。
- [x] 2.2 测试 `tests/test_table_claims.py`：
  - 匹配、值错、单位错、review/abstain/unknown、0 候选、多候选同值/异值、
    文本换行归一、数字/单位比较。
  - 验证：`pytest tests/test_table_claims.py -q`。

## Phase 3：审计集成

- [x] 3.1 `src/knowmcp/claims.py`：
  - 公开 `summarize_claims(claims, truncated)`（由 `_summary` 重命名/包装），
    供审计在 table 覆盖后重算 support。
- [x] 3.2 `src/knowmcp/services/audit.py`：
  - 构造 `AnswerAuditService(..., facts: FactsService | None = None)`；
  - `_build_claims` 解析 `table` 字段，生成与 claims 对齐的 `TableClaim | None`；
    `row/col` 必填，`table_id` 可空；
  - `_check`/`Evidence` 带上 `table_id` / `table_quality`（从 chunk metadata）；
  - 对每个 table claim：
    - table_id 空时从 claim citations 的唯一 table_id 推断；多个/没有 →
      `partial/ambiguous_table`；
    - 调 `facts.lookup(collection,row,col,table_id,include_abstain=True,
      include_review=True,limit=20)`；
    - 无 facts 服务/无 facts → `partial/table_facts_unavailable`；
    - 用 `assess_table_claim` 覆盖该 claim 结果，保留 `text/index`；
  - 表格 citation 但 claim 无 table 坐标 → 若词面结果 supported，改为
    `partial/unverified_cell`（unsupported 保留）；
  - 重算 `support`；`table_check` 进入 claim 结果和 `answer_audits.support` JSON。
- [x] 3.3 `src/knowmcp/app.py`：`AnswerAuditService(..., facts=self.facts)`。
- [x] 3.4 测试 `tests/test_answer_audit.py`：
  - Markdown 表：正确 table claim → supported；
  - 错值 → unsupported/cell_value_mismatch；
  - table citation 无坐标 → partial/unverified_cell；
  - 单一 table citation 推断 table_id；
  - 多 table citation 无 table_id → partial/ambiguous_table；
  - 非表格 claim 不回归；
  - review/abstain/unknown 用 fake facts 或纯函数覆盖。
  - 验证：`pytest tests/test_answer_audit.py tests/test_table_claims.py -q`。

## Phase 4：协议、文档与全量

- [x] 4.1 `docs/agent-prompt.md`：表格答案传
  `table: {table_id?, row, col, value?}`；说明无 row/col 会 partial。
- [x] 4.2 `docs/design.md`、`readme.md`、`CHANGELOG.md`：table-aware claim 契约、
  质量策略、facts 限制（图片表/旧索引）。
- [x] 4.3 端到端：索引 Markdown/CSV 表 → search → submit_answer：
  - 正确 row/col/value → `supported`；
  - 改 value → `unsupported/cell_value_mismatch`；
  - 缺 row/col → `partial/unverified_cell`；
  - `get_answer_audit` 读回 `table_check`。
- [ ] 4.4 （可选但推荐）真实表格 31 题复测：从题目的“行/列”标签构造 table claim，
  看 2 个 wrong but supported 是否被 `cell_value_mismatch` 拦住；结果写入
  `docs/reppit/table-aware-claim/evaluation.md`。
- [x] 4.5 全量：`pytest -q --ignore=tests/test_index_interruption.py`
- [x] 4.6 lint：`ruff check <changed files>`
- [x] 4.7 回写 plan.md 证据；`git status` 检查，提交需用户确认。

## 偏差记录

| 时间 | 阶段 | 计划内容 | 实际做法 | 原因 |
| --- | --- | --- | --- | --- |
| 2026-11-27 | Phase 3 | 表格 citation 无坐标时只降级 supported | partial 也改为 `unverified_cell` | 词面 partial 仍不是单元格验证，统一标记更容易解释 |
| 2026-11-27 | Phase 3 | 表值比较 | 先做数字/短数字单元格比较，再做文本包含；中文单位金额用文本，不做换算 | 避免 `8` 命中 `2018`；`value_num` 对亿元为 None |
| 2026-11-27 | Phase 4 | 可选 31 题复测 | 本轮未做，保留为 4.4 | 需要从题目/网格生成坐标与 facts，另立实验 |

## 最终验证证据

| 时间 | 命令 | 结果 | 备注 |
| --- | --- | --- | --- |
| 2026-11-27 | `pytest tests/test_sqlite_store.py tests/test_facts.py -q` | 47 passed | Phase 1 table_id 过滤 |
| 2026-11-27 | `pytest tests/test_table_claims.py -q` | 13 passed | Phase 2 纯函数 |
| 2026-11-27 | `ruff check <changed files>` | All checks passed | Phase 1-2 |
| 2026-11-27 | `pytest tests/test_answer_audit.py -q` | 26 passed | Phase 3 table claim 集成/推断/无坐标 fallback |
| 2026-11-27 | 端到端：Markdown 表 | 正确 row/col/value → ok/supported；错值 → partial/unsupported/cell_value_mismatch；无坐标 → partial/unverified_cell；readback 一致 | Phase 4 |
| 2026-11-27 | `pytest -q --ignore=tests/test_index_interruption.py` | 628 passed, 4 skipped | Phase 4 全量 |
| 2026-11-27 | `ruff check <changed files>` | All checks passed | Phase 4 |

- 未覆盖项：图片表（无 facts）；旧索引 facts 缺 table_id/quality；多表同标签的自动消歧；
  中文单位换算（12.3亿元 vs 1,230,000,000元）；4.4 真实 31 题 table-aware 复测；
  Qdrant facts 后端；严格 per-conversation。
- 手工观察：Markdown 表 `table_id=markdown:table:0`，facts 按 table_id 命中；正确 claim
  `ok/supported`，错值 `partial/unsupported/cell_value_mismatch`，无坐标
  `partial/unverified_cell`，`get_answer_audit` 读回一致。

## 交接与阻塞信息

- 当前进度：Phase 1-4 完成（4.4 可选复测未做），全量 628 passed / 4 skipped，lint 通过；
  4.7 已提交。
- 未决问题：是否继续做 4.4 真实 31 题 table-aware 复测；是否需要图片表 facts 或单位换算。
- 下一步：确认提交信息后提交并推送 table-aware claim；后续若做复测，先从题目“行/列”标签
  和 grid 生成 table claim，验证 2 个 wrong but supported 是否被 cell_value_mismatch 拦住。
