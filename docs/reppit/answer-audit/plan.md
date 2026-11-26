# Plan: 答案级归因

> 基于 `proposal.md` 方案 A；quote 可选，传了就严格校验。

- 选定方案：A（显式 `submit_answer` + 审计表）
- 状态：Phase 1-4 完成

## 明确不做（Non-Goals）

- 不做语义蕴含/NLI；quote 校验只证明句子在原文中。
- 不自动生成答案，不替 agent 选证据。
- 不在没有 `submit_answer` 调用时自动归因。
- 本轮不做审计查看 UI。
- 不做会话证据账本（方案 C）。
- 不做审计记录清理/保留策略（本轮保留全部）。

## Phase 1：审计表与 IndexState

- [x] 1.1 `src/knowmcp/db_schema.py`：`INDEX_MIGRATIONS` 追加 `answer_audits` 表
  - 字段：`id TEXT PRIMARY KEY, collection TEXT, question TEXT, answer TEXT,
    citations TEXT（JSON）, status TEXT, created_at REAL`；
  - 索引：`(collection, created_at)`。
- [x] 1.2 `src/knowmcp/indexing/state.py`：新增
  - `save_answer_audit(record: dict) -> None`
  - `list_answer_audits(collection: str | None, limit: int) -> list[dict]`
  - `get_answer_audit(audit_id: str) -> dict | None`
- [x] 1.3 测试：`tests/test_db_schema.py` 断言表存在；`tests/test_answer_audit.py` 覆盖写入/读取/按 collection 过滤。
  - 验证：`.\.venv\Scripts\python.exe -m pytest tests/test_db_schema.py tests/test_answer_audit.py -q`

## Phase 2：审计服务与校验

- [x] 2.1 新模块 `src/knowmcp/services/audit.py`：`AnswerAuditService(state, store)`
  - `submit(collection, question, answer, citations) -> dict`
    - citations 接受 `str` 或 `{"chunk_id", "quote"}`；
    - 用 `store.read_context(collection, chunk_id, 0, 0)` 取原文；
    - 校验：chunk 存在；quote 归一化（NFKC + 空白折叠）后包含于原文；
    - 单条状态：`ok` / `chunk_not_found` / `quote_mismatch`；
    - 总状态：全部 ok → `ok`；部分 ok → `partial`；无有效引用或空列表 → `invalid`；
    - 生成 `audit_id`（uuid4 hex），写入 IndexState，返回记录。
  - `list(collection, limit)`、`get(audit_id)`。
- [x] 2.2 测试：正确 quote、错误 quote、不存在 chunk、无 quote、空引用、多引用混合。
  - 验证：`.\.venv\Scripts\python.exe -m pytest tests/test_answer_audit.py -q`

## Phase 3：接入 App 与 MCP

- [x] 3.1 `src/knowmcp/app.py`：`self.audit = AnswerAuditService(self.state, self.store)`。
- [x] 3.2 `src/knowmcp/server.py`：新增三个工具
  - `submit_answer(collection, question, answer, citations)`
  - `list_answer_audits(collection=None, limit=20)`
  - `get_answer_audit(audit_id)`
  - 返回审计记录；`limit` 限定 1..100。
- [x] 3.3 测试：`tests/test_context.py` 或新文件，monkeypatch `get_app`，验证 submit/list/get 的返回结构与状态。
  - 验证：`.\.venv\Scripts\python.exe -m pytest tests/test_answer_audit.py tests/test_context.py -q`

## Phase 4：协议、文档与端到端

- [x] 4.1 `docs/agent-prompt.md`：在回答完成后调用 `submit_answer`，引用 chunk_id + quote；
  `partial`/`invalid` 时修正引用或明确说明证据不足。
- [x] 4.2 `docs/design.md`、`readme.md`、`CHANGELOG.md`：归因契约、工具、限制。
- [x] 4.3 端到端：索引小文档 → search → 用正确 quote 提交 → `ok`；伪造 quote → `quote_mismatch`；
  `list_answer_audits` 能查到记录。
- [x] 4.4 全量回归：`.\.venv\Scripts\python.exe -m pytest -q --ignore=tests/test_index_interruption.py`
- [x] 4.5 lint：`.\.venv\Scripts\python.exe -m ruff check <changed files>`

## 偏差记录

| 时间 | 阶段 | 计划内容 | 实际做法 | 原因 |
| --- | --- | --- | --- | --- |
| 2026-11-26 | Phase 2 | quote 归一化：NFKC + 空白折叠 | 额外加 `casefold()` | 大小写差异不应算伪造引用 |

## 最终验证证据

| 时间 | 命令 | 结果 | 备注 |
| --- | --- | --- | --- |
| 2026-11-26 | `pytest tests/test_answer_audit.py tests/test_db_schema.py -q` | 13 passed | Phase 1 表与 IndexState |
| 2026-11-26 | `pytest tests/test_answer_audit.py -q` | 8 passed | Phase 2/3 服务与工具 |
| 2026-11-26 | 端到端：索引 → search → submit | 正确 quote → `ok`；伪造 quote → `invalid/quote_mismatch`；list=2；get=ok | Phase 4 |
| 2026-11-26 | `pytest -q --ignore=tests/test_index_interruption.py` | 535 passed, 3 skipped | 全量 |
| 2026-11-26 | `ruff check <changed files>` | All checks passed | lint |

- 未覆盖项：agent 是否真的会调用 `submit_answer` 未验证（协议层，无法强制）；
  审计保留策略未做；语义蕴含未判断；会话证据账本（方案 C）未做。
- 手工观察：端到端输出 `good: ok ok`、`bad: invalid quote_mismatch`、`list: 2`、`get: ok`；
  关闭并重开 manifest DB 后记录仍在。

## 交接与阻塞信息

- 当前进度：计划完成，待确认。
- 未决问题：无（A、quote 可选已确认）。
- 下一步：确认后从 Phase 1 开始。
