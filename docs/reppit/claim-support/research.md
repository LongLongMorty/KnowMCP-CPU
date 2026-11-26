# Research: Claim-level 支持校验

> 只描述现状与实测，不含修改建议。

## 结论摘要

- 当前 `submit_answer` 只校验两件事：引用的 chunk 存在，可选 `quote` 出现在 chunk 原文中。
  它明确不判断“引文是否支持结论”（`services/audit.py` 模块 docstring）。
- 审计记录只有 `citations`（JSON）和 `status`（`ok/partial/invalid`），没有 claim、support
  或逐句证据字段；`answer_audits` 表也没有对应列。
- `submit_answer` 的服务端能看到完整答案和每个引用 chunk 的原文（`store.read_context`），
  因此可以在提交时做本地、确定性的 claim 级检查，不需要新增模型或索引。
- 现有 `quotes.query_terms`（CJK 二元组 + 英文词 + 数字）与 `quotes.select_quote`
  （句子/表格行选择、硬换行拼接、表格守卫、IDF）可以直接复用，给 claim 找证据句。
- 可行性 spike：数字缺失、主题词缺失能稳定判为不支持；但“同一数字不同单位”
  （`12,851,007.45 万元` vs 原文 `元`）在纯词面覆盖下会被误判为支持，必须单独做单位检查。

## 关键文件与位置

| 关注点 | 文件:行号 | 说明 |
| --- | --- | --- |
| 审计服务 | `src/knowmcp/services/audit.py:1` | 模块 docstring 明确“不判断证据是否支持结论” |
| 提交入口 | `src/knowmcp/services/audit.py:40` | `submit()` 校验引用、汇总 `ok/partial/invalid`、写库 |
| 单条校验 | `src/knowmcp/services/audit.py:102` | `_check()`：`read_context` 取原文；chunk 存在、quote 包含、账本子集 |
| 引用归一化 | `src/knowmcp/services/audit.py:84` | 接受 `str` 或 `{chunk_id, quote}`，最多 50 条 |
| MCP 工具 | `src/knowmcp/server.py:337` | `submit_answer(collection, question, answer, citations)` |
| 审计读取 | `src/knowmcp/server.py:359` | `list_answer_audits` / `get_answer_audit` |
| 审计表 | `src/knowmcp/db_schema.py:167` | `answer_audits(id, collection, question, answer, citations, status, created_at)` |
| 表映射 | `src/knowmcp/indexing/state.py:14` | `_answer_audit_row()` 只解析 citations/status |
| 写入/读取 | `src/knowmcp/indexing/state.py:418` | `save_answer_audit` / `list` / `get` |
| 会话账本 | `src/knowmcp/services/ledger.py` | 进程内 chunk 集合；`not_retrieved` 判定 |
| 引文工具 | `src/knowmcp/quotes.py` | `query_terms()`、`select_quote()`、硬换行与表格守卫 |
| Agent 协议 | `docs/agent-prompt.md:16` | 只要求 submit_answer + quote；无 claim 支持检查 |
| 设计说明 | `docs/design.md:586` | 明确“只证明句子在原文里，不判断支持结论” |

## 数据流

```text
agent 组装答案
  → submit_answer(collection, question, answer, citations)
  → AnswerAuditService.submit
      → _normalize_citations：str / {chunk_id, quote}，最多 50
      → _check：store.read_context 取原文
          → chunk_not_found / quote_mismatch / not_retrieved / session_unavailable / ok
      → 汇总 status：ok / partial / invalid
      → IndexState.save_answer_audit
  → list_answer_audits / get_answer_audit 读回
```

当前没有“答案 → 逐句 claim → 每条 claim 的证据”路径；`citations` 是扁平列表，
不区分哪条引用支持哪一句。服务端在提交时能拿到引用 chunk 的完整原文，但只做了
子串/存在性检查。

## 可复用的现有能力

- `quotes.query_terms(text)`：NFKC + CJK 二元组 + 英文词；可直接用于 claim 词项。
- `quotes.select_quote(text, query, max_chars)`：在 chunk 内选最相关句子/表格行，
  返回 `(quote, start, end)`；可直接用于 claim 的证据句。
- `services/audit._normalize(text)`：NFKC + 空白折叠 + casefold；可复用于 quote/claim 比较。
- `store.read_context(collection, chunk_id, 0, 0)`：SQLite/Qdrant 都返回完整 chunk 文本。
- `IndexState` 的迁移/JSON 字段模式：`reports`、`answer_audits` 已有先例。
- 现有 554 个测试与 `test_answer_audit.py` 的提交/账本/MCP 覆盖。

## 实测（可行性 spike）

临时脚本（未入库）用 `query_terms` + 数字集合 + `select_quote` 对以下样本打分：

| claim | 证据原文 | 结果 |
| --- | --- | --- |
| `The answer is 42.` | `Hello world. The answer is 42.` | supported，coverage 1.0 |
| `The answer is 43.` | `Hello world. The answer is 42.` | unsupported，missing number `43` |
| `本期计提坏账准备 12,851,007.45 元。` | 同句 | supported，coverage 1.0 |
| `本期计提坏账准备 12,851,007.45 万元。` | `…12,851,007.45 元。…` | **supported，coverage 0.875**（单位错误未被抓住） |
| `应收账款余额为 200,000,000 元。` | 原文 `168,038,519.79 元` | unsupported，missing number |
| `公司经营稳定。` | 只有坏账/应收账款句 | unsupported，coverage 0.0 |
| `公司计提了约 1285 万元坏账准备。` | 原文 `12,851,007.45 元` | unsupported（数字不一致，保守） |

结论：

- 数字缺失是最强、最稳定的信号；
- 主题词覆盖能区分“完全无关”的 claim；
- **单位/量纲必须单独检查**，否则 `万元` 与 `元` 会被误判为支持；
- 改写/同义表达会被保守地判为不支持（误报，而不是漏报）；
- 否定词尚未处理：`未计提` 与 `计提` 的主题词高度重叠，纯覆盖会误判。

claim 拆分 spike：

```text
2025年营收为12.3亿元。净利润为2.1亿元，同比增长15%。
- 经营现金流为正。
→ ["2025年营收为12.3亿元。", "净利润为2.1亿元,同比增长15%。", "经营现金流为正。"]
```

NFKC 会把全角逗号归一为半角；如果 claim 需要与原始答案做“是否出现在答案中”的比对，
必须保留原文或使用归一化后的答案。

## 测试与验证方式

- 现有审计测试：`pytest tests/test_answer_audit.py -q`（8 个服务/工具用例）。
- 现有 schema 测试：`pytest tests/test_db_schema.py -q`（迁移与并发）。
- 全量：`pytest -q --ignore=tests/test_index_interruption.py`（当前 554 passed / 4 skipped）。
- lint：`ruff check <changed files>`。
- claim 级新增测试应覆盖：拆分、数字一致/缺失、单位不一致、无引用、无有效引用、
  逐 claim 引用、claim 不在答案中、旧审计记录迁移。

## 未确认事项 / 风险

- **不是语义蕴含**：词面/数字覆盖只能抓“明显没有证据”的 claim；同义改写、反义、
  否定、隐含推理仍可能误判。
- **单位/量纲**：需要显式单位表（元/万元/亿元/千元/百万元/美元/%、‰ 等）；未覆盖的
  单位会保守误报或漏报。
- **否定词**：`不/未/无/没有/not/no` 与证据重叠时，纯覆盖会判支持；需要单独的
  否定线索检查，否则这是最危险的漏报之一。
- **claim 与引用的映射**：现有 `citations` 是扁平列表；若不做逐 claim 引用，只能把
  所有 claim 对所有引用检查，精度和可解释性都下降。
- **证据长度**：一个 chunk 可能很长；逐 claim × 引用做 `select_quote` 需要上限
  （claim 数、引用数、候选 chunk 数），否则提交延迟不可控。
- **行为兼容**：`answer_audits` 没有 support 列；新增列需要迁移。旧记录没有 claim
  结果，读取时必须容忍。
- **agent 是否读取**：已有实验证明 metadata 字段容易被忽略；claim 结果如果只放在
  JSON 深层字段，agent 可能仍然只看 `status`。需要决定是否让 `status` 纳入支持结果，
  或在顶层给 warning。
- **表格质量**：引用的 review/abstain 表格即使词面支持，结构化值仍可能错；
  claim 检查目前不感知 `table_quality`。
- **性能**：现有 `submit_answer` 已逐引用 `read_context`；claim 检查会增加
  `query_terms`/`select_quote` 的 CPU 开销，需要实测提交延迟。
- **数据规模**：没有真实用户答案集，阈值（0.5/0.8、数字严格度）只能先用合成样例和
  现有测试校准，不能宣称准确率。
