# Research: Evidence ledger 持久化

> 只描述现状与实测，不含修改建议。

## 结论摘要

- 当前 `EvidenceLedger` 是**进程内**、按 `ctx.session` 对象（`id()`）分桶的 OrderedDict；
  服务重启或新建 MCP 连接后，旧记录不可见。
- `submit_answer` 用 `ledger.contains(session_key, chunk_id)` 判断 `not_retrieved`；账本丢失后，
  即使 chunk 仍在索引里，也会被判 `not_retrieved`。
- MCP Python SDK 1.30.0 的 `Context` **没有稳定的 `session_id`**；实测：
  - `ctx.session.client_params.clientInfo` 可用（内存通道为 `name="mcp", version="0.1.0"`）；
  - `ctx.client_id` 来自请求 `_meta`，内存通道为 `null`；
  - `ctx.request_context.request` 在内存通道为 `None`；HTTP 传输下是 Starlette Request，
    但 SSE/Streamable HTTP 的 transport session 在服务重启后通常失效，不能作为持久 key。
- `IndexState` 是 manifest SQLite，已有迁移、锁和 JSON 存储模式；适合新增账本表。
- 没有 `ctx.session_id` 时，持久化只能选：
  - 客户端维度（`clientInfo.name/version` + 可选 `_meta.client_id`）；
  - 调用方显式传入的会话 token；
  - 全局 TTL（不区分客户端/会话）。

## 关键文件与位置

| 关注点 | 文件:行号 | 说明 |
| --- | --- | --- |
| 账本实现 | `src/knowmcp/services/ledger.py:18` | `EvidenceLedger`：进程内、500/会话、TTL 2h |
| 会话 key | `src/knowmcp/server.py:37` | `_session_key(ctx)` 返回 `ctx.session` 对象或 `None` |
| 记录入口 | `src/knowmcp/server.py:47` | `_remember(ctx, chunk_ids)`；7 个读工具调用 |
| 审计依赖 | `src/knowmcp/services/audit.py:244` | `_check` 调 `contains`，`not_retrieved` 判定 |
| 审计服务装配 | `src/knowmcp/app.py:65` | `self.ledger = EvidenceLedger()`；未注入 state |
| 状态库 | `src/knowmcp/indexing/state.py` | SQLite manifest，锁 + 迁移 |
| 迁移 | `src/knowmcp/db_schema.py:108` | `INDEX_MIGRATIONS`；已有 `answer_audits`、`reports` |
| 现有测试 | `tests/test_evidence_ledger.py` | 进程内隔离、上限、TTL、clear |
| MCP 会话测试 | `tests/test_answer_audit.py:152` | 新连接当前被视为新账本 |

## 数据流

```text
search / read_context / lookup_facts ...
  → server._remember(ctx, chunk_ids)
  → _session_key(ctx) -> ctx.session 对象
  → EvidenceLedger.record(key, ids)   # 进程内 OrderedDict
  ...
submit_answer
  → AnswerAuditService._check
  → EvidenceLedger.contains(key, chunk_id)
  → ok / not_retrieved
```

账本只回答“这个 key 是否拿到过这个 chunk”；它不判断正确性或语义支持。

## MCP 会话身份实测（2026-11-27）

用 `create_connected_server_and_client_session` 在内存通道 probe：

```json
{
  "client_id": null,
  "session_type": "ServerSession",
  "client_params": {
    "protocolVersion": "2025-11-25",
    "clientInfo": {"name": "mcp", "title": null, "version": "0.1.0"}
  },
  "request": "None"
}
```

补充：

- `create_connected_server_and_client_session(..., client_info=...)` 可以模拟不同客户端；
- `Context` 没有 `session_id` 属性；`ctx.session` 是对象，跨连接/重启会变；
- Streamable HTTP 的 `mcp-session-id` 与 SSE 的 `session_id` 是 transport 级；
  服务重启后一般不能复用，不能单独承担“跨重启”语义；
- `ctx.client_id` 只有客户端在 `_meta` 显式提供时才有值，不能假设存在。

## 可复用的现有能力

- `IndexState`：迁移、`threading.Lock`、SQLite 连接、JSON 字段（`answer_audits` / `reports`）。
- `EvidenceLedger` 的 500 条上限、TTL、按 key 隔离逻辑可直接映射到 SQL。
- `_session_key` / `_remember` 是唯一入口，改动集中。
- `AnswerAuditService` 只需要 `contains(key, chunk_id)`，接口可保持不变。
- 现有测试已覆盖 TTL、上限、隔离；可扩展为持久化版本。

## 测试与验证方式

- 账本单元：`pytest tests/test_evidence_ledger.py -q`
- 审计/账本：`pytest tests/test_answer_audit.py -q`
- 迁移：`pytest tests/test_db_schema.py -q`
- 全量：`pytest -q --ignore=tests/test_index_interruption.py`（当前 594 passed / 4 skipped）
- lint：`ruff check <changed files>`

## 未确认事项 / 风险

- **会话语义会变**：没有稳定 `session_id` 时，按客户端持久化会让同一客户端的多个会话共享
  “最近检索过”的集合；现有测试“new connection has its own ledger”会失效，需要改成
  “same client survives reconnect / different client isolated”。
- **clientInfo 可伪造/重复**：`name/version` 不是安全身份；本地单用户可接受，多用户共享
  服务时需要 `_meta.client_id` 或显式 token。
- **旧数据**：新表为空；旧进程内记录不会迁移（重启后本来就没有）。
- **数据库增长**：需要 TTL prune + 每 scope 500 上限；只在 record/contains 时 prune。
- **多进程**：SQLite 共享可工作，但要确认 WAL/锁行为；不能假设单进程。
- **direct 调用**：没有 `Context` 时仍应跳过子集校验并标 `session_unavailable`，不能写账本。
- **性能**：每次 search 写 N 条；需实测对查询延迟的影响，避免逐条 commit。
- **隐私**：持久化 clientInfo 可能暴露客户端名称；只存 hash 或明确记录策略。
