# Proposal: 答案级归因

> 基于 `research.md`。每条方案都能独立落地。

## 方案对比

| 方案 | 做法 | 改动范围 | 优点 | 缺点 | 风险 |
| --- | --- | --- | --- | --- | --- |
| **A. 显式提交 + 审计表（推荐）** | 新增 `submit_answer(collection, question, answer, citations[])`：校验 chunk 存在、quote 是否在原文中，写入 manifest DB；配套 `list_answer_audits` / `get_answer_audit` | `db_schema.py`、`indexing/state.py`、新 `services/audit.py`、`app.py`、`server.py`、agent prompt、测试 | 真正可审计；能抓住伪造 quote；与现有 SQLite 存储一致 | 依赖 agent 主动调用；新增表和工具 | 中 |
| B. 无状态校验 | 只加 `verify_citations(collection, citations[])`，返回校验结果，不落库 | `server.py`、`quotes.py` 复用、测试 | 改动小；能即时发现假引用 | 没有审计记录，问题问完就没了；不满足“归因留痕” | 低 |
| C. 会话证据账本 | 服务端记录每次 search/read 返回的 chunk，`submit_answer` 要求引用是账本子集；需 FastMCP session 身份 | 上面 A + session 中间件 + 账本表 | 能抓住“引用了没检索过的证据”；最强 | 依赖 session 支持（当前未使用）；状态多、清理复杂 | 高 |

## 明确不做（Non-Goals）

- 不做语义蕴含/NLI 判断：quote 校验只证明“句子在原文里”，不证明“句子支持结论”。
- 不自动生成答案，也不替 agent 选证据。
- 不在没有 `submit_answer` 调用的情况下自动归因。
- 本轮不做 Web UI 的审计查看页。
- 不做跨库/跨文档的实体级归因（只到 chunk + quote）。
- 不做会话级证据账本（方案 C 留到后续）。

## 推荐

- **推荐：方案 A**
- 理由：
  - 用户要的是“归因留痕”，B 不留痕，C 需要先补 session 能力；
  - A 复用 `IndexState` 的迁移/锁/JSON 存储模式，改动集中且可测试；
  - 校验 quote 能直接发现最常见的坏引用（伪造或引用错句）。
- **不推荐本轮做 C**：收益是“防伪造检索来源”，但依赖尚未接入的 session 上下文，适合在 A 稳定后硬化。

## 待用户决策

- [ ] 选哪个方案？（建议 A）
- [ ] `quote` 是否必填？建议：可选；传了就严格校验，不传只校验 chunk 存在。
- [ ] 审计保留策略：本轮不清理 / 只保留最近 N 条？（建议本轮不清理，后续加）
