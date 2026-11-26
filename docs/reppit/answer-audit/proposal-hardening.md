# Proposal: 归因硬化（会话证据账本）

> 基于 `research.md`，含已验证的会话注入 spike。

## 问题

`submit_answer` 目前只校验 chunk 存在和 quote 在原文中。agent 可以引用**任何存在但从没检索过**的 chunk，归因仍是自报。

目标：让引用可验证为“本次会话检索到的证据”。

## 方案对比

| 方案 | 做法 | 改动范围 | 优点 | 缺点 | 风险 |
| --- | --- | --- | --- | --- | --- |
| **A. Context 注入账本（推荐）** | 读工具与 `submit_answer` 追加 `ctx: Context \| None = None`；进程内 `EvidenceLedger` 按 `id(ctx.session)` 记录返回的 chunk_id；submit 校验子集，新增 `not_retrieved` | `server.py`、新 `services/ledger.py`、`app.py`、`services/audit.py`、测试 | 自动记录，agent 不会“忘记传”；无需协议改动；spike 已验证可行 | 账本在内存，重启/重连丢失；签名变化；多进程/无状态部署不适用 | 中 |
| B. 客户端 session token | 读工具与 submit 增加 `session_id` 参数，账本按字符串键；可持久化 | `server.py`、`services/ledger.py`、服务端存储 | 跨重连、无状态部署可用；可持久化 | 每个工具都要传；agent 容易漏传或传错；可伪造 | 中 |
| C. 维持现状 | 不记录检索集，只校验 chunk/quote | 无 | 零改动 | 无法发现“没检索过却引用”；归因仍是自报 | 低 |

## 明确不做（Non-Goals）

- 不做语义蕴含/NLI；账本只证明“检索过”，不证明“支持结论”。
- 不自动捕获答案；仍依赖 `submit_answer`。
- 不做跨进程/跨实例的持久会话账本（A 明确是进程内）。
- 不做审计 UI、清理策略。
- 不做 quote 级账本（只记 chunk_id）。

## 推荐

- **推荐：方案 A**
- 理由：
  - spike 已验证 `Context` 注入不破坏 schema，且 session 在同一连接内稳定；
  - 自动记录，不增加 agent 协议负担；
  - 改动集中在 server 与一个新服务，可测试。
- **不推荐 B**：需要每个工具传 token，漏传就退化成现状，且 token 可伪造。
- **不推荐 C**：不解决“引用没检索过的证据”。

## A 的设计要点

```text
EvidenceLedger（进程内）
  key = id(ctx.session)
  value = OrderedDict[chunk_id -> timestamp]
  cap = 500 / session，TTL = 2h

读工具返回后 record(chunk_id)
submit_answer 对每条引用：
  - chunk 不存在 -> chunk_not_found
  - 不在账本 -> not_retrieved
  - quote 不匹配 -> quote_mismatch
  - 否则 -> ok
```

- `ctx is None`（直接调用/测试）：跳过子集校验，单条状态记 `session_unavailable`，避免测试与脚本被卡死；
- 新增单条状态 `not_retrieved`；总状态仍为 `ok` / `partial` / `invalid`。

## 待用户决策

- [ ] 选 A 还是 B？（建议 A）
- [ ] 账本上限与 TTL：500 chunk / 2 小时是否合适？
- [ ] `ctx is None` 时：跳过校验并标 `session_unavailable`（建议），还是直接判失败？
