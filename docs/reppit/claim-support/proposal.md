# Proposal: Claim-level 支持校验

> 基于 `research.md`。目标：把“引文存在”升级为“claim 在引用证据中有词面/数字支持”，
> 并明确它不是语义蕴含。
>
> 实施后校准发现方向词误报（净流入 vs 净流出），method 在实际代码中升为
> `lexical_numeric_v2`；结果与决策见 `evaluation.md`。

## 方案对比

| 方案 | 做法 | 改动范围 | 优点 | 缺点 | 风险 |
| --- | --- | --- | --- | --- | --- |
| **A. 本地确定性 claim 支持（推荐）** | 拆分 claim；可选逐 claim 引用；数字/单位/词面 IDF 覆盖；否定线索；写入审计 | 新 `claims.py`、`services/audit.py`、`server.py`、`db_schema.py`、`indexing/state.py`、测试、agent prompt、文档 | 纯本地、确定性、无模型；能抓数字编造和明显无证据；可持久化/回查 | 不是语义蕴含；同义改写会保守误报；需要 schema/API 变更 | 中 |
| B. 可选语义 judge（NLI / LLM） | `support_mode="lexical|nli|off"`；本地 NLI ONNX 或外部 LLM 判定 | 上面的 A + 模型/客户端、校准集、超时与成本控制 | 能处理同义、否定、蕴含 | CPU 延迟/模型体积；外部 LLM 破坏本地优先；结果非确定；需要标注校准 | 高 |
| C. 仅 agent 侧 claims 协议 | 只给 `submit_answer` 加 `claims`，逐 claim 校验引用是否存在；不支持判断 | `server.py`、`audit.py`、测试 | 改动最小；逐 claim 归因更清晰 | 不解决“支持结论”；服务端仍只验存在性 | 低 |

## 明确不做（Non-Goals）

- 不做默认语义蕴含/NLI；不把词面覆盖称为“事实正确”。
- 不自动改写答案，不替 agent 选证据。
- 不新增 embedding/检索调用；claim 只对已提交引用做检查。
- 不做 Web UI 的 claim 详情页。
- 不强制每个 claim 必须单独引用（可选；缺省回退到顶层引用）。
- 不改变审计保留策略。
- 不处理跨语言翻译、同义词词典、反义词词典。

## 推荐

- **推荐：A**，并把 `status` 纳入支持结果（A2，见下）。
- 理由：
  - 数字缺失/单位错误是文档 RAG 最常见、最危险的幻觉，确定性检查就能抓住；
  - 纯本地、无模型，符合 CPU-only 约束；
  - 结果可持久化，后续能接 NLI/LLM judge 而不推翻数据结构；
  - 先建立“支持/不支持”的协议，再谈语义准确率。
- **不推荐 B 本轮做**：没有标注集校准，CPU NLI 延迟和模型体积不可控；外部 LLM 违背本地优先。
- **不推荐 C**：它只把“引用存在”拆得更细，仍然不回答“是否支持”。

## A 的设计要点

### 1. Claim 拆分

新模块 `src/knowmcp/claims.py`：

- 输入答案，输出 `[{text, start, end}]`；
- 先按行/列表项，再按 `。！？!?；;` 与英文句末 `. ` 切分；
- 去掉 Markdown 列表前缀；短于 4 字符的碎片并入上一句（纯数字保留）；
- 单条超过 400 字符时按 `，,` 再切；
- 上限 40 条，超出标记 `truncated=true`；
- 保留原文偏移，便于“claim 是否真的出现在答案中”。

### 2. 可选逐 claim 引用

`submit_answer(..., claims=[{"text": "...", "citations": ["chunk_id", {"chunk_id": "...", "quote": "..."}]}])`

- `claims` 缺省：自动拆分答案，所有 claim 对顶层 `citations` 检查；
- `claims` 提供：
  - claim 的引用单独校验（chunk/quote/账本），并并入审计的 citations 去重集合；
  - 某条 claim 没有引用时，回退到顶层 `citations`；
  - claim 文本归一化后必须出现在 `answer` 中，否则 `unchecked/claim_not_in_answer`。

### 3. 支持判定（`lexical_numeric_v1`）

对每条 claim：

- **词项**：复用 `quotes.query_terms`；按候选 chunk 的 document frequency 做 IDF 权重；
- **数字**：`Decimal` 归一化（去千分位），claim 的数字必须出现在证据中，否则 `unsupported`；
- **单位**：识别 `元/万元/亿元/千元/百万元/美元/万美元/%/‰` 等；同一数字在 claim 与证据
  都有单位且不一致 → `unsupported/unit_mismatch`；
- **覆盖**：`coverage = Σ IDF(命中词项) / Σ IDF(全部词项)`；
  - `>= 0.8` → `supported`
  - `0.5 ~ 0.8` → `partial`
  - `< 0.5` → `unsupported`
- **否定线索**：claim 含 `不/未/无/没有/not/no/never/without` 且最佳证据句不含 → `partial/negation_unverified`；
- **证据句**：复用 `quotes.select_quote` 取最佳句子/表格行，返回 `quote` + `quote_span`；
- **无有效引用/无词项** → `unchecked`。

### 4. 输出

`submit_answer` / `get_answer_audit` 增加：

```json
{
  "status": "partial",
  "support": {
    "method": "lexical_numeric_v1",
    "status": "partial",
    "total": 3,
    "supported": 2,
    "partial": 0,
    "unsupported": 1,
    "unchecked": 0,
    "truncated": false,
    "warning": "1/3 claims lack lexical/numeric support in the cited chunks..."
  },
  "claims": [
    {
      "index": 0,
      "text": "2025年营收为12.3亿元。",
      "status": "supported",
      "coverage": 1.0,
      "numbers_ok": true,
      "missing_numbers": [],
      "missing_terms": [],
      "reason": null,
      "evidence": [
        {"chunk_id": "...", "status": "ok", "coverage": 1.0,
         "quote": "...", "quote_span": [12, 48]}
      ]
    }
  ]
}
```

- `support.status`：`supported` / `partial` / `unsupported` / `unchecked`；
- 顶层 `warning`：`partial/unsupported` 时给一句明确指令，避免 agent 忽略深层字段；
- 单条 claim 的 `evidence` 最多 3 条，`missing_terms` 最多 8 个，控制 payload。

### 5. `status` 语义

- **A1（保守兼容）**：`status` 仍只表示引用合法性；claim 结果只放 `support` + 顶层 warning。
  - 风险：agent 只看 `status=ok` 时仍可能忽略不支持。
- **A2（推荐）**：`status` 变成总体结论：
  - `invalid`：没有有效引用；
  - `partial`：引用部分有效，或任一 claim 为 `partial/unsupported`；
  - `ok`：引用有效，且没有 `partial/unsupported` claim（`unchecked` 允许）；
  - `support` 仍给明细。
  - 兼容性：现有测试的答案多为 `42`/`a`，前者 supported、后者 unchecked，预计不破。

### 6. 持久化

- `answer_audits` 增加 `support TEXT`（JSON），迁移步骤追加到 `INDEX_MIGRATIONS`；
- 旧记录 `support=NULL`，读取返回 `None`；
- `save_answer_audit` 写 `record.get("support")`；
- 不新增清理策略。

### 7. 测试与验证

- `tests/test_claims.py`：拆分、数字、单位、否定、无引用、截断；
- `tests/test_answer_audit.py`：支持/不支持/逐 claim 引用/claim 不在答案/旧记录迁移；
- MCP：`submit_answer` 带 `claims`，返回 `support`；
- 端到端：真实 chunk（含 `168,038,519.79`）→ 正确 claim supported，改数字/单位 unsupported；
- 全量：`pytest -q --ignore=tests/test_index_interruption.py`；
- lint：`ruff check <changed files>`。

## 待用户决策

- [ ] 选 A / B / C？（建议 A）
- [ ] `status` 用 A1（只表示引用合法）还是 A2（纳入 support）？（建议 A2）
- [ ] 是否接受“保守误报”：同义改写、未覆盖的单位换算可能标 `partial/unsupported`，
  需要人工/agent 复核？（建议接受；安全优先）
- [ ] `claims` 是否可选、缺省自动拆分并回退顶层引用？（建议是）
