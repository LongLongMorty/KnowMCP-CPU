# Plan: 归因硬化（会话证据账本）

> 基于 `proposal-hardening.md` 方案 A；上限 500 chunk / 2h；ctx 缺失时跳过并标记。

- 选定方案：A（Context 注入 + 进程内账本）
- 状态：Phase 1-4 完成

## 明确不做（Non-Goals）

- 不做语义蕴含/NLI；账本只证明“检索过”。
- 不自动捕获答案；仍依赖 `submit_answer`。
- 不做跨进程/跨实例的持久账本；进程重启即丢。
- 不做审计 UI、清理策略（TTL 之外）。
- 不做 quote 级账本（只记 chunk_id）。

## Phase 1：EvidenceLedger

- [x] 1.1 新模块 `src/knowmcp/services/ledger.py`
  - `EvidenceLedger(max_per_session=500, ttl_seconds=7200)`
  - `record(session_key: int | None, chunk_ids) -> None`
    - `None` 键直接忽略；
    - `OrderedDict` 去重、move-to-end；
    - 超过 500 时淘汰最旧；记录时顺带清理超过 2h 的条目。
  - `contains(session_key, chunk_id) -> bool`
    - 键不存在/已过期返回 False。
  - 线程锁保护；提供 `clear()` 供测试。
- [x] 1.2 测试：`tests/test_evidence_ledger.py`
  - 记录/命中；不同会话隔离；超过 500 淘汰最旧；TTL 过期；`None` 键忽略。
  - 验证：`.\.venv\Scripts\python.exe -m pytest tests/test_evidence_ledger.py -q`

## Phase 2：审计服务接入账本

- [x] 2.1 `src/knowmcp/services/audit.py`
  - 构造参数增加 `ledger: EvidenceLedger`；
  - `submit(..., session_key: int | None = None)`；
  - 单条判定顺序：
    1. chunk 不存在 → `chunk_not_found`
    2. quote 存在且不匹配 → `quote_mismatch`
    3. `session_key is None` → `session_unavailable`
    4. 不在账本 → `not_retrieved`
    5. 否则 → `ok`
  - 总状态：全部 `ok` → `ok`；部分 `ok` → `partial`；否则 `invalid`；
    `session_unavailable` 视为“未阻断”，不把直接调用判成 invalid（与“跳过并标记”一致）。
- [x] 2.2 `src/knowmcp/app.py`：`self.ledger = EvidenceLedger()`；
  `AnswerAuditService(self.state, self.store, self.ledger)`。
- [x] 2.3 测试：检索过的 chunk → `ok`；未检索 → `not_retrieved`；无 session →
  `session_unavailable`；错误 quote 优先报 `quote_mismatch`。
  - 验证：`.\.venv\Scripts\python.exe -m pytest tests/test_answer_audit.py -q`

## Phase 3：工具注入与记录

- [x] 3.1 `src/knowmcp/server.py`：导入 `Context`；新增
  `_session_key(ctx: Context | None) -> int | None`。
- [x] 3.2 给读工具追加 `ctx: Context | None = None`（放参数末尾，spike 已验证
  不影响 schema）：
  - `search`、`search_across`、`read_context`、`read_context_by_parent`、
    `read_table_source`、`lookup_facts`；
  - 返回后把 chunk_id 记入账本（facts 取 `citation.chunk_id`）。
- [x] 3.3 `submit_answer` 追加 `ctx`，把 `session_key` 传给审计服务。
- [x] 3.4 集成测试：用 `mcp.shared.memory.create_connected_server_and_client_session(server.mcp)`
  - monkeypatch `server.get_app` 返回测试 App；
  - `search` → 用返回的 chunk_id `submit_answer` → `ok`；
  - 直接 `submit_answer` 一个没检索过的 chunk → `not_retrieved`；
  - 同一连接两次调用 session 稳定（spike 已证，测试再覆盖一次）。
  - 验证：`.\.venv\Scripts\python.exe -m pytest tests/test_answer_audit.py -q`

## Phase 4：协议、文档与回归

- [x] 4.1 `docs/agent-prompt.md`：说明 `not_retrieved` 的含义——必须先 search/read 再引用。
- [x] 4.2 `docs/design.md`、`readme.md`、`CHANGELOG.md`：账本范围、上限、TTL、限制。
- [x] 4.3 全量回归：`.\.venv\Scripts\python.exe -m pytest -q --ignore=tests/test_index_interruption.py`
- [x] 4.4 lint：`.\.venv\Scripts\python.exe -m ruff check <changed files>`

## 偏差记录

| 时间 | 阶段 | 计划内容 | 实际做法 | 原因 |
| --- | --- | --- | --- | --- |
| 2026-11-26 | Phase 1 | 账本键用 `id(ctx.session)` | 直接用 session 对象作键，并在记录时全局清理过期会话 | `id()` 在对象回收后可能复用，新连接会继承旧账本 |

## 最终验证证据

| 时间 | 命令 | 结果 | 备注 |
| --- | --- | --- | --- |
| 2026-11-26 | `pytest tests/test_evidence_ledger.py -q` | 5 passed | 记录/隔离/上限/TTL |
| 2026-11-26 | `pytest tests/test_answer_audit.py -q` | 12 passed | 含内存 MCP 会话集成 |
| 2026-11-26 | 内存 MCP 客户端：search → submit | 同会话 `ok`；未检索 `not_retrieved`；新连接 `not_retrieved` | Phase 3 |
| 2026-11-26 | `pytest -q --ignore=tests/test_index_interruption.py` | 543 passed, 3 skipped | 全量 |
| 2026-11-26 | `ruff check <changed files>` | All checks passed | lint |

- 未覆盖项：多进程/多实例部署（账本不共享）；服务重启后账本丢失；无状态 HTTP 重连后
  会得到新会话、需重新检索；不做语义蕴含判断。
- 手工观察：内存 MCP 客户端两次调用 session 稳定；`search` 后引用为 `ok`，
  没检索过的 chunk 为 `not_retrieved`，新连接同样为 `not_retrieved`。

## 交接与阻塞信息

- 当前进度：计划完成，待确认。
- 未决问题：无（A、500/2h、跳过并标记已确认）。
- 下一步：确认后从 Phase 1 开始。
