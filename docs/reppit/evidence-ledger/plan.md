# Plan: Evidence ledger 持久化

> 基于 `proposal.md` 方案 A；接受同一客户端多个会话共享账本；无 clientInfo 时保留进程内
> `ctx.session` fallback。

- 选定方案：A（客户端维度持久化）
- 状态：Phase 1-4 完成，已提交

## 明确不做（Non-Goals）

- 不做 B 的显式 `session_id`；不追求严格 per-conversation 隔离。
- 不把 SSE/Streamable HTTP 的 transport session id 当持久身份。
- 不迁移旧进程内账本。
- 不做多租户认证、加密、权限。
- 不改 claim support / answer audit 的校验逻辑。
- 不做 Web 审计 UI、保留策略扩展（仍 2h / 500）。
- 不改变 `ok` / `not_retrieved` 状态名，但文档明确 scope 是客户端而不是单次会话。

## Phase 1：SQLite 表与 IndexState

- [x] 1.1 `src/knowmcp/db_schema.py`：`INDEX_MIGRATIONS` 追加
  `evidence_ledger(scope TEXT, chunk_id TEXT, retrieved_at REAL, PRIMARY KEY(scope,chunk_id))`
  与 `(scope, retrieved_at)` 索引。
- [x] 1.2 `src/knowmcp/indexing/state.py` 新增：
  - `record_evidence(scope, chunk_ids, now)`：UPSERT，按 scope 删 TTL 过期，再按 500 上限
    删除最旧；
  - `contains_evidence(scope, chunk_id, cutoff)`：过期删除并返回 False；
  - `clear_evidence(scope=None)`。
- [x] 1.3 测试 `tests/test_db_schema.py`：
  - 新库存在表/索引；
  - 旧库迁移后存在表；
  - 列名与主键。
  - 验证：`pytest tests/test_db_schema.py -q`。

## Phase 2：EvidenceLedger 双路径

- [x] 2.1 `src/knowmcp/services/ledger.py`：
  - `EvidenceLedger(state: IndexState | None = None, max_per_session=500, ttl_seconds=2h)`；
  - `record/contains`：字符串 key 且 state 存在 → `state.record_evidence/contains_evidence`；
    其他 key → 现有进程内 OrderedDict；
  - `clear`：内存 + `state.clear_evidence()`；
  - 保留现有 TTL/上限常量与内存 prune。
- [x] 2.2 测试 `tests/test_evidence_ledger.py`：
  - 持久化：新 ledger 实例仍 `contains`；
  - scope 隔离；
  - TTL（monkeypatch `time.time`）；
  - 500 上限（持久化路径）；
  - 非字符串 key 仍走内存；
  - `clear`。
  - 验证：`pytest tests/test_evidence_ledger.py -q`。

## Phase 3：客户端身份与装配

- [x] 3.1 `src/knowmcp/server.py`：
  - `_session_key(ctx)` 优先从 `ctx.session.client_params.clientInfo` 取 name/version，
    拼 `ctx.client_id`（可能 None），返回 `sha256(...).hexdigest()`；
  - 取不到 clientInfo 时返回 `ctx.session` 对象（进程内 fallback）；
  - `ctx is None` 返回 None。
- [x] 3.2 `src/knowmcp/app.py`：`self.ledger = EvidenceLedger(self.state)`。
- [x] 3.3 测试 `tests/test_answer_audit.py`：
  - 现有 `test_mcp_session_ledger` 改为“同一 clientInfo 的新连接仍 ok”；
  - 用 `create_connected_server_and_client_session(..., client_info=Implementation(name="other"))`
    验证不同客户端 `not_retrieved`；
  - 直接无 Context 仍 `session_unavailable`；
  - 新 `AnswerAuditService`/ledger 实例在同一 state 上仍能通过。
  - 验证：`pytest tests/test_answer_audit.py -q`。

## Phase 4：文档、端到端与全量回归

- [x] 4.1 `docs/design.md`：账本从“进程内”改为“客户端维度持久化”；说明 scope 语义、
  TTL/500、fallback、`not_retrieved` 的含义。
- [x] 4.2 `docs/agent-prompt.md`：说明账本按客户端 app 持久化，重启后同客户端仍可验证，
  但不是严格 per-conversation。
- [x] 4.3 `readme.md`、`CHANGELOG.md`：行为与限制。
- [x] 4.4 端到端：
  - MCP 连接 A：search → submit_answer → `ok`；
  - 断开后同 clientInfo 新连接：同一 chunk → `ok`；
  - 不同 clientInfo：同一 chunk → `not_retrieved`；
  - 重启模拟：关闭并重开 `IndexState`，新 ledger → 旧 scope 仍 `contains`；
  - 观察 search 延迟无明显退化（记录一次 100 次 search 的粗略耗时）。
- [x] 4.5 全量：`pytest -q --ignore=tests/test_index_interruption.py`
- [x] 4.6 lint：`ruff check <changed files>`
- [x] 4.7 回写 plan.md 证据；`git status` 检查，提交需用户确认。

## 偏差记录

| 时间 | 阶段 | 计划内容 | 实际做法 | 原因 |
| --- | --- | --- | --- | --- |
|  |  |  |  |  |

## 最终验证证据

| 时间 | 命令 | 结果 | 备注 |
| --- | --- | --- | --- |
| 2026-11-27 | `pytest tests/test_db_schema.py tests/test_evidence_ledger.py -q` | 23 passed | Phase 1 表/迁移/IndexState |
| 2026-11-27 | `ruff check src/knowmcp/db_schema.py src/knowmcp/indexing/state.py ...` | All checks passed | Phase 1 |
| 2026-11-27 | `pytest tests/test_evidence_ledger.py -q` | 14 passed | Phase 2 持久化/TTL/上限/内存 fallback |
| 2026-11-27 | `pytest tests/test_answer_audit.py tests/test_evidence_ledger.py tests/test_db_schema.py -q` | 49 passed | Phase 3 clientInfo scope + 同客户端重连/异客户端隔离 |
| 2026-11-27 | 端到端：scope 隔离 + 关闭/重开 App | 同 scope 重启后 readback ok；异 scope false | Phase 4 |
| 2026-11-27 | 账本开销：100 次 record + 1000 次 contains | write 0.642 ms/op；read 0.004 ms/op | Phase 4 |
| 2026-11-27 | `pytest -q --ignore=tests/test_index_interruption.py` | 606 passed, 4 skipped | Phase 4 全量 |
| 2026-11-27 | `ruff check <changed files>` | All checks passed | Phase 4 |

- 未覆盖项：多进程/WAL 并发压力；clientInfo 伪造/重复；严格 per-conversation 隔离（需 B）；
  SSE/Streamable HTTP 真实客户端的 clientInfo 分布；TTL 后旧行清理的长期体积；旧进程内账本迁移。
- 手工观察：同 scope 重启后 readback 成功，异 scope 返回 false；账本写入 0.642 ms/op、
  读取 0.004 ms/op（100/1000 次本地 SQLite 测试）。

## 交接与阻塞信息

- 当前进度：Phase 1-4 完成，全量 606 passed / 4 skipped，lint 通过；改动已提交。
- 未决问题：无（A、客户端共享、进程内 fallback 已确认）。严格按会话隔离仍需 B 的显式
  `session_id`，本轮不做。
- 下一步：确认提交信息后提交并推送。后续若接多用户/多租户，先补 `_meta.client_id` 或
  显式 session token，并做 SQLite 多进程压力测试。
