# Research: 答案级归因

> 只描述现状，不含修改建议。

## 结论摘要

- 服务端**看不到最终答案**：MCP 工具只返回证据，答案由外部 agent 组合，服务端没有“提交答案”的入口。
- 当前没有会话身份：`server.py` 未使用 FastMCP 的 `Context`/session，工具之间无法自动关联“同一个问题查过哪些证据”。
- `IndexState` 是**与向量后端无关**的 SQLite manifest（`indexing/state.py`），已有 `reports` 表作为持久化先例，适合放审计记录。
- 两个向量后端都实现了 `store.read_context(collection, chunk_id, 0, 0)`，可用于按 chunk_id 取原文做校验。
- `citation.quote` / `quote_span` 已存在，可以用来校验“引用的句子是否真的在 chunk 里”。

## 关键文件与位置

| 关注点 | 文件:行号 | 说明 |
| --- | --- | --- |
| MCP 工具定义 | `src/knowmcp/server.py` | 只返回证据，无提交答案入口 |
| 会话上下文 | `src/knowmcp/server.py` | 未使用 `Context`/session；工具无会话关联 |
| manifest 存储 | `src/knowmcp/indexing/state.py:14` | `IndexState`，SQLite，带迁移与锁 |
| manifest 迁移 | `src/knowmcp/db_schema.py:108` | `INDEX_MIGRATIONS` 元组，逐条执行 |
| 既有表先例 | `src/knowmcp/db_schema.py:160` | `reports` 表：collection/report_id/source/inferred/overrides |
| 报告服务 | `src/knowmcp/reports.py:105` | `ReportService(state, retrieval, settings)` |
| 取 chunk 原文 | `src/knowmcp/vectorstore/base.py:86` | `read_context`；SQLite 与 Qdrant 均实现 |
| 引文 | `src/knowmcp/models.py` | `citation.quote` / `quote_span` |
| agent 协议 | `docs/agent-prompt.md` | 可加入“提交答案”步骤，但无法强制执行 |

## 数据流

```text
用户问题
  → agent 调 search / read_context / lookup_facts
  → 服务端返回 chunks + citation（含 quote / table_quality）
  → agent 在服务端之外组合答案
  → （当前）服务端不知道答案用了哪些证据
```

没有“答案 → 证据”的回传路径，因此归因需要新增一个**显式提交**步骤。

## 可复用的现有能力

- `IndexState`：迁移、锁、JSON 字段持久化（`reports` 表先例）。
- `store.read_context`：按 chunk_id 取回文本，用于校验 quote 是否真实存在。
- `citation.quote`：可直接作为被校验的引文。
- `App` 服务装配模式：`reports/facts/sync` 的初始化方式可复制。
- **缺口**：没有答案提交工具、没有审计表、没有会话关联。

## 测试与验证方式

- 单元测试：新增 `tests/test_answer_audit.py`，覆盖 quote 命中 / 不命中 / chunk 不存在 / 无引文。
- 服务层：`AnswerAuditService.submit/list/get`。
- 回归：`.\.venv\Scripts\python.exe -m pytest -q --ignore=tests/test_index_interruption.py`
- lint：`.\.venv\Scripts\python.exe -m ruff check <changed files>`
- 端到端：索引一个小文档 → search → submit_answer（正确/伪造 quote）→ 检查返回状态与 `list_answer_audits`。

## 会话注入 spike（2026-11-26，已验证）

用 `mcp.shared.memory.create_connected_server_and_client_session` 在内存里跑 FastMCP：

- `ctx: Context | None = None` 放在参数末尾，不影响现有业务参数；
- `ctx` 被 `find_context_parameter` 识别，**不进入工具 inputSchema**；
- 同一连接内两次调用 `id(ctx.session)` 相同；不同连接不同；
- `client_id` 在内存通道为 `None`，不能作为会话键；`id(ctx.session)` 可用；
- 结论：**会话证据账本可行**，不需要客户端传 token。

## 未确认事项 / 风险

- **agent 是否愿意调用**：归因依赖 agent 主动提交；不调用就没有记录。这是协议约束，不是自动能力。
- 会话级“只允许引用检索过的证据”需要 FastMCP session 支持，当前未使用，未验证。
- quote 校验只能证明“句子在 chunk 里”，不能证明“句子支持结论”（无语义蕴含）。
- 审计表会增长，需要保留策略（本轮可先不限，或只保留最近 N 条）。
- `IndexState` 是 manifest DB；审计与索引状态同库，清理索引时不应误删审计（需注意）。
- 顺带发现（不处理）：`server.py` 没有统一 request/session 上下文，未来做会话账本需要先补。
