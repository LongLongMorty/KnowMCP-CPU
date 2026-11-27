# Proposal: Evidence ledger 持久化

> 基于 `research.md`。目标：让 `submit_answer` 的“引用必须是检索过的证据”在服务重启/
> 重连后仍然可验证，同时不引入不存在的稳定 session id。

## 方案对比

| 方案 | 做法 | 改动范围 | 优点 | 缺点 | 风险 |
| --- | --- | --- | --- | --- | --- |
| **A. 客户端维度持久化（推荐）** | scope = hash(`clientInfo.name/version` + 可选 `_meta.client_id`)；`evidence_ledger` 表按 scope/chunk_id 存时间；TTL 2h、每 scope 500 | `db_schema.py`、`state.py`、`ledger.py`、`server.py`、`app.py`、测试、文档 | 自动、跨重启/重连、无 API 变更、SQLite 单文件 | 同一客户端的多个会话共享“最近检索过”集合；clientInfo 不是安全身份 | 中 |
| B. 调用方显式 session token | 读工具和 `submit_answer` 增加可选 `session_id`；scope = 客户端 hash + session_id | A + 8 个工具签名 + agent 协议 | 真正按会话隔离、可跨重启 | 所有 agent 都要改；不传就退化；接口面变大 | 中高 |
| C. 全局 TTL | 只按 chunk_id + 时间存，不区分客户端 | `state.py`、`ledger.py`、`app.py` | 最简单、无身份问题 | 任何客户端检索过就算通过；审计承诺明显变弱 | 高（语义） |

## 明确不做（Non-Goals）

- 不改 claim support 的词面/judge 逻辑。
- 不把 transport session（SSE `session_id` / `mcp-session-id`）当成跨重启身份。
- 不迁移旧进程内账本（重启后本来就没有）。
- 不做多租户认证、权限或加密；本地单用户为前提。
- 不做 Web 审计 UI、保留策略扩展（仍 2h / 500）。
- 不自动改写 `submit_answer` 的 `status` 名称（仍使用 `ok` / `not_retrieved`），但文档明确
  “检索范围”是 client-scoped。

## 推荐

- **推荐 A**：
  - MCP 1.30 没有稳定 `session_id`，A 是唯一不需要改 agent 协议、又能跨重启的确定性方案；
  - SQLite 表与现有 `IndexState` 迁移/锁一致；
  - 用 `clientInfo` + 可选 `client_id` 做 scope，至少能把不同客户端隔离；
  - 如果以后需要严格会话隔离，可在此基础上加 B 的可选 `session_id`。
- **不推荐 C**：任何客户端的一次检索会让所有客户端通过，审计承诺失真。
- **B 暂不做**：8 个工具加参数、agent 协议升级，收益是更细粒度；等 A 稳定后再加。

## A 的设计要点

### 1. Scope key

`server._session_key(ctx)`：

- 优先 `ctx.session.client_params.clientInfo`：
  - `raw = f"{name}\x1f{version}\x1f{ctx.client_id or ''}"`；
  - 返回 `sha256(raw).hexdigest()`（字符串 → 持久化）。
- 没有 clientInfo / 取不到时：返回 `ctx.session` 对象（非字符串 → 保持进程内）。
- `ctx is None`：返回 `None`，`AnswerAuditService` 继续标 `session_unavailable`。

这样：

- 同一客户端 app（同名同版本）跨连接/重启共享账本；
- 不同客户端 app 隔离；
- 取不到身份的调用不会误写持久表。

### 2. 表与迁移

`INDEX_MIGRATIONS` 追加：

```sql
CREATE TABLE IF NOT EXISTS evidence_ledger (
    scope       TEXT NOT NULL,
    chunk_id    TEXT NOT NULL,
    retrieved_at REAL NOT NULL,
    PRIMARY KEY (scope, chunk_id)
);
CREATE INDEX IF NOT EXISTS ix_evidence_ledger_scope
    ON evidence_ledger(scope, retrieved_at);
```

`IndexState` 增加：

- `record_evidence(scope, chunk_ids, now)`：`INSERT ... ON CONFLICT ... DO UPDATE`，
  随后按 scope prune TTL 和 500 上限；
- `contains_evidence(scope, chunk_id, cutoff)`：查时间，过期删除并返回 False；
- `clear_evidence(scope=None)`：测试/维护用。

### 3. EvidenceLedger

- 构造：`EvidenceLedger(state: IndexState | None = None, max_per_session=500, ttl_seconds=2h)`。
- `record(key, ids)`：
  - `key` 是 `str` 且 `state` 存在 → 持久化；
  - 否则走现有进程内 OrderedDict（测试/无身份 fallback）。
- `contains(key, chunk_id)`：同上分流。
- `clear()`：清理内存；有 state 时清空表（仅测试/维护）。
- `_prune` 逻辑保留给内存；SQL 侧 prune 在 `record_evidence` 内完成。

### 4. App / Server

- `app.py`：`self.ledger = EvidenceLedger(self.state)`。
- `server.py`：`_session_key` 返回字符串 hash 或对象；`_remember` 不变。
- `AnswerAuditService` 不变（仍只调 `contains`）。

### 5. 测试

- `tests/test_evidence_ledger.py`：
  - 持久化：新 `EvidenceLedger(state)` 仍能 `contains`；
  - scope 隔离：scope A 有、scope B 无；
  - TTL 过期（monkeypatch `time.time`）；
  - 500 上限（持久化路径）；
  - 非字符串 key 仍走内存；
  - `clear`。
- `tests/test_answer_audit.py`：
  - 现有 `test_mcp_session_ledger` 改为“同一 clientInfo 新连接仍 ok”；
  - 用 `create_connected_server_and_client_session(..., client_info=Implementation(name="other"))`
    验证不同客户端 `not_retrieved`；
  - 直接调用无 Context 仍 `session_unavailable`。
- `tests/test_db_schema.py`：新表/迁移；旧 DB 加表。
- 全量回归 + ruff。

### 6. 文档

- `docs/design.md`：账本从“进程内”改为“client-scoped 持久化”；
  明确不是“本次会话”，重启后同客户端仍可验证；
- `docs/agent-prompt.md`：说明 `not_retrieved` 的 scope；
- `readme.md` / `CHANGELOG.md`：行为与限制；
- `docs/reppit/evidence-ledger/plan.md` 记录阶段证据。

## 待用户决策

- [ ] 选 A / B / C？（建议 A）
- [ ] 是否接受“同一客户端多个会话共享检索账本”的语义？（A 的前提；建议接受，本地单用户）
- [ ] 是否保留 `ctx.session` 对象作为无 clientInfo 时的进程内 fallback？（建议保留）
