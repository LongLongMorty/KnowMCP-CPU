# Plan: Claim-level 支持校验

> 基于 `proposal.md` 方案 A；`status` 采用 A2（纳入 support）；`claims` 可选 +
> 自动拆分 + 顶层引用回退；接受确定性检查的保守误报。

- 选定方案：A（本地确定性 claim 支持）
- 状态：Phase 1-7 完成，已提交

## 明确不做（Non-Goals）

- 不做默认语义蕴含/NLI，不引入新模型或外部 LLM。
- 不自动改写答案，不替 agent 选证据。
- 不新增检索/embedding 调用；只检查已提交引用。
- 不做 Web UI 的 claim 详情页。
- 不强制每个 claim 单独引用；缺省回退顶层 `citations`。
- 不改变审计保留策略，不做历史记录回填。
- 不处理跨语言翻译、同义词/反义词词典。

## Phase 1：claim 拆分与支持评分（纯函数）

- [x] 1.1 新建 `src/knowmcp/claims.py`：
  - `MAX_CLAIMS=40`、`MAX_CLAIM_CHARS=400`、`MAX_MISSING_TERMS=8`；
  - `split_claims(answer) -> {"claims": [{text,start,end}], "truncated": bool}`：
    - 按行/列表项、`。！？!?；;`、英文 `. ` 切分；
    - 去 Markdown 列表前缀；<4 字符碎片并入上一句（纯数字保留）；
    - 超过 400 字符按 `，,` 再切；保留原文偏移；
  - `claim_terms(text)`：复用 `quotes.query_terms`，排除纯数字 token；
  - `extract_numbers(text)`：`Decimal` 归一化（去千分位、支持正负号）；
  - `extract_units(text)`：`元/万元/亿元/千元/百万元/美元/万美元/千美元/%/‰` 等，
    映射 `(family, scale)`；
  - `has_negation(text)`：`不/未/无/没有/非` + `not/no/never/without/n't`；
  - `assess_claims(claims, evidence, default_citations) -> dict`：
    - `evidence: {chunk_id: {text, status, source_path}}`；
    - 每条 claim 的候选引用：自身 citations，缺省回退 default；
    - 只使用 `ok` / `session_unavailable` 的引用；
    - IDF 覆盖（`1/df`），阈值 `>=0.8 supported`、`>=0.5 partial`、其余 `unsupported`；
    - 数字缺失 → `unsupported/missing_numbers`；
    - 单位冲突 → `unsupported/unit_mismatch`；
    - 否定线索缺失 → `partial/negation_unverified`；
    - 只有数字、没有词项时按数字判定（coverage=1.0）；数字缺失 → unsupported；
    - 无有效引用，或既无词项也无数字 → `unchecked`；
    - 最佳证据句复用 `quotes.select_quote`，返回 `quote/quote_span`；
    - 汇总 `support`（total/supported/partial/unsupported/unchecked/truncated/warning）。
- [x] 1.2 测试 `tests/test_claims.py`：
  - 中英文/列表/短碎片/截断拆分；
  - 数字一致/缺失、正负、千分位；
  - `万元` vs `元` 单位冲突；`%` vs `‰`；
  - 否定线索；无引用/无词项；
  - IDF 多证据选择；`select_quote` 证据句。
  - 验证：`pytest tests/test_claims.py -q` 全绿；`ruff check src/knowmcp/claims.py tests/test_claims.py`。

## Phase 2：审计持久化与服务集成

- [x] 2.1 `src/knowmcp/db_schema.py`：
  - 追加迁移 `_answer_audit_support`：`PRAGMA table_info(answer_audits)` 无 `support` 时
    `ALTER TABLE answer_audits ADD COLUMN support TEXT`；
  - 追加到 `INDEX_MIGRATIONS` 末尾。
- [x] 2.2 `src/knowmcp/indexing/state.py`：
  - `save_answer_audit` INSERT 增加 `support`（JSON：
    `{"summary": record.support, "claims": record.claims}`）；
  - `_answer_audit_row` 解析 `support`，返回 `support` 摘要 + `claims` 列表；
  - 旧记录 `support=NULL` → `support=None`、`claims=[]`。
- [x] 2.3 `src/knowmcp/services/audit.py`：
  - `submit(..., claims: list[dict] | None = None)`；
  - `_normalize_claims`：`text` 必填；citations 接受 str/`{chunk_id,quote}`；
    claim 文本归一化后必须出现在 answer 中，否则 `claim_not_in_answer`；
  - claim 引用并入顶层 citations 去重集合（总数上限 50）；
  - `_check` 保留内部 `_text` 供支持评分，写库前移除；
  - 计算 `support`/`claims`；
  - `status` A2：
    - citations 无效 → `invalid`；
    - citations partial 或 support `partial/unsupported` → `partial`；
    - 其余 → `ok`；
  - `support` 为 `partial/unsupported` 时顶层 `warning`；
  - `submit` 返回 `support`/`claims`/`warning`。
- [x] 2.4 测试 `tests/test_answer_audit.py` + `tests/test_db_schema.py`：
  - 自动拆分：数字正确 → supported/ok；改数字 → unsupported/partial；
  - 单位错误 → unsupported/unit_mismatch；
  - 逐 claim 引用：不同 claim 引用不同 chunk；
  - claim 不在答案中 → unchecked；
  - 无引用 → invalid + support unchecked；
  - 旧记录无 support 列 → 迁移后返回 `support=None`；
  - 旧记录写入/读取兼容。
  - 验证：`pytest tests/test_answer_audit.py tests/test_db_schema.py -q` 全绿。

## Phase 3：MCP 接口与 Agent 协议

- [x] 3.1 `src/knowmcp/server.py`：
  - `submit_answer(..., claims: list[dict[str, Any]] | None = None, ctx=None)`；
  - docstring 说明 claims 结构、`support.status`、A2 的 `status` 语义；
  - `list_answer_audits` / `get_answer_audit` 返回 support/claims。
- [x] 3.2 `docs/agent-prompt.md`：
  - 多句答案优先传 `claims`（text + citations）；
  - 检查 `support.status`：`partial/unsupported` 时修正答案、补证据或说明证据不足；
  - 强调 `status=ok` 不再只代表引用存在；
  - 说明词面/数字检查的边界（同义改写、否定、单位）。
- [x] 3.3 测试 MCP：
  - `submit_answer` 带 claims 的返回结构；
  - 顶层 warning；
  - `get_answer_audit` 读回 support/claims；
  - 现有 `test_mcp_session_ledger` 不回归。
  - 验证：`pytest tests/test_answer_audit.py -q`。

## Phase 4：文档、端到端与全量回归

- [x] 4.1 `docs/design.md`：答案级归因段落增加 claim support 契约、A2 status、
  `lexical_numeric_v2` 方法与限制（Phase 5 补充方向词）。
- [x] 4.2 `readme.md`、`CHANGELOG.md`：功能与边界。
- [x] 4.3 端到端：索引包含 `168,038,519.79` 的文本 → search → submit_answer：
  - 正确 claim → `supported/ok`；
  - 改数字 → `unsupported/partial` + warning；
  - 改单位 → `unit_mismatch`；
  - `get_answer_audit` 读回一致。
- [x] 4.4 全量：`.\\.venv\\Scripts\\python.exe -m pytest -q --ignore=tests/test_index_interruption.py`
- [x] 4.5 lint：`.\\.venv\\Scripts\\python.exe -m ruff check <changed files>`
- [x] 4.6 回写 plan.md 偏差记录/证据；`git status` 检查，提交需用户确认。

## Phase 5：校准集与方向冲突修复

- [x] 5.1 `tests/fixtures/claim_support/cases.jsonl`：36 个带标签样例，覆盖 exact、
  wrong_number、wrong_unit、missing_subject、negation、direction、paraphrase、unchecked、
  multi_evidence。
- [x] 5.2 `scripts/eval_claim_support.py`：加载 JSONL，输出 supported recall、contradiction
  rejection、false positives/negatives、分类统计；`--json`；`--sweep` 扫描
  supported/partial 阈值。
- [x] 5.3 `tests/test_claim_support_eval.py`：schema、baseline 无 false positive、
  paraphrase 已知漏报、contradiction 分类全部拒绝、缺文件报错。
- [x] 5.4 校准发现 `dir-inflow`（净流入 vs 净流出）被误判 supported；新增方向词冲突检查
  （增长/下降、增加/减少、流入/流出、高于/低于等），`reason=direction_unverified`；
  method 升为 `lexical_numeric_v2`；补单测。
- [x] 5.5 新增 `docs/reppit/claim-support/evaluation.md`，记录数据集、结果、阈值扫描和
  “为什么不降阈值 / 为什么暂不接 NLI”的决策。
- [x] 5.6 全量回归 + lint + 提交。

## Phase 6：语义 judge 校准

- [x] 6.1 `scripts/eval_claim_judge.py`：读取 36 例，逐 claim 调用 reader 模型，
  输出 verdict/reason/耗时；支持断点续跑、`--json`。
- [x] 6.2 跑 `opencode-go/deepseek-v4.1-flash`：36 次调用，约 5.5 分钟。
- [x] 6.3 结果：supported 13/13、contradiction 20/20、unchecked 3/3、FP 0、FN 0；
  词面版为 9/13、20/20、FP 0、FN 4；平均 9.13s/claim。
- [x] 6.4 新增 `docs/reppit/claim-support/judge-eval.md`，结论：judge 仅作离线/可选复核，
  不进入默认运行时；默认继续用 `lexical_numeric_v2`。
- [x] 6.5 是否接入运行时 judge / 更新 agent 自检协议，待用户决定。

## Phase 7：真实答案 claim-support 评测

- [x] 7.1 `tests/fixtures/claim_support/real_cases.jsonl`：21 道真实表格题 + 10 道对抗表，
  含 question/gold/raw_text/grid。
- [x] 7.2 `scripts/eval_real_claim_support.py`：reader 生成 value/answer/citation，
  claim support 只用 raw OCR text；输出 correctness、support、citation、延迟。
- [x] 7.3 `tests/test_real_claim_support_eval.py`：fixture schema、JSON 解析、错误排除与
  wrong/correct 支持统计。
- [x] 7.4 跑 `opencode-go/deepseek-v4.1-flash` 31 题；30 题有效，1 题 CLI 超时。
- [x] 7.5 新增 `docs/reppit/claim-support/real-eval.md`：结果、错误分类、结论。
- [x] 7.6 结论：真实表格问答上纯文本 claim support 不够；下一步应做 table-aware claim
  （table_id + row/col + table_quality），不继续调词面阈值/加 judge。
- [x] 7.7 全量回归 + lint + 提交。

## 偏差记录

| 时间 | 阶段 | 计划内容 | 实际做法 | 原因 |
| --- | --- | --- | --- | --- |
| 2026-11-26 | Phase 2/4 | 候选证据按词面覆盖排序 | 先保留含 claim 数字的 chunk，再从“数字/单位兼容”的候选中取 coverage | 防止 5 个高词面但数字错误的 chunk 把真正含数字的 chunk 排掉，或让错误数字的 chunk 拉高 coverage |
| 2026-11-26 | Phase 2/4 | `truncated` 只作为标记 | 截断且其余 supported 时把 support 改为 partial，并在 warning 中说明后文未检查 | 不能把“没检查完”报告为 supported |
| 2026-11-27 | Phase 5 | 校准集只测量现有阈值 | 发现 `dir-inflow`（净流入 vs 净流出）false positive；新增方向词冲突检查，method 升为 `lexical_numeric_v2` | 词面覆盖 0.89，不拦截会放过方向相反的结论 |
| 2026-11-27 | Phase 5 | 扫描阈值找更优组合 | 0.4/0.3 先产生 2 个 wrong-subject FP，保持 0.8/0.5 | 降阈值换不到 paraphrase 召回，安全优先 |
| 2026-11-27 | Phase 6 | 用真实 complex PDF reader 答案做评测 | 改为在 36 例校准集上跑 LLM judge | 仓库缺少 `.cache/reader-*.py`、complex PDF 题目/证据/逐题 judgments；真实评测需先重建 runner 和数据集 |
| 2026-11-27 | Phase 7 | 真实答案评测 | 改用 table benchmark 的 31 题（21 真实表 + 10 对抗表），用 value 作为 claim | complex PDF 数据缺失；表格题有 gold/raw/grid，能直接验证真实 reader 答案；整句含题干框架，value 才是可核验 claim |

## 最终验证证据

| 时间 | 命令 | 结果 | 备注 |
| --- | --- | --- | --- |
| 2026-11-26 | `pytest tests/test_claims.py -q` | 17 passed | Phase 1 拆分/数字/单位/否定/逐 claim |
| 2026-11-26 | `ruff check src/knowmcp/claims.py tests/test_claims.py` | All checks passed | Phase 1 |
| 2026-11-26 | `pytest tests/test_claims.py tests/test_answer_audit.py tests/test_db_schema.py -q` | 48 passed | Phase 2 服务/迁移/claim 支持 |
| 2026-11-26 | 迁移测试：旧 `answer_audits` 表插入 7 列记录后迁移 | `support` 列新增，旧记录为 NULL | Phase 2 |
| 2026-11-26 | `pytest tests/test_answer_audit.py tests/test_claims.py tests/test_db_schema.py -q` | 49 passed | Phase 3 MCP claims 参数与持久化 |
| 2026-11-26 | `ruff check <changed files>` | All checks passed | Phase 3 |
| 2026-11-26 | 端到端：真实 chunk（12,851,007.45 元） | 正确数字 `ok/supported`；错误数字 `partial/unsupported/missing_numbers`；错误单位 `partial/unsupported/unit_mismatch`；readback 一致 | Phase 4 |
| 2026-11-26 | `pytest -q --ignore=tests/test_index_interruption.py` | 583 passed, 4 skipped | Phase 4 全量 |
| 2026-11-26 | `ruff check <changed files>` + `git diff --check` | All checks passed / no whitespace errors | Phase 4 |
| 2026-11-27 | `python scripts/eval_claim_support.py` | 36 cases；supported 9/13、contradiction 20/20、unchecked 3/3、FP 0、FN 4（全部 paraphrase） | Phase 5 |
| 2026-11-27 | `python scripts/eval_claim_support.py --sweep` | 0.8/0.5：FP0/FN4；0.4/0.3：FP2/FN4；0.25/0.15：FP2/FN3；降阈值先伤 wrong-subject | Phase 5 |
| 2026-11-27 | 方向冲突修复：`dir-inflow` 从 supported 变 partial | contradiction 20/20；method 升为 `lexical_numeric_v2` | Phase 5 |
| 2026-11-27 | `pytest tests/test_claim_support_eval.py tests/test_claims.py -q` | 28 passed | Phase 5 |
| 2026-11-27 | `pytest -q --ignore=tests/test_index_interruption.py` | 591 passed, 4 skipped | Phase 5 全量 |
| 2026-11-27 | `ruff check <changed files>` | All checks passed | Phase 5 |
| 2026-11-27 | `python scripts/eval_claim_judge.py --limit 2` | 2/2 supported；约 9.1s/claim | Phase 6 smoke |
| 2026-11-27 | `python scripts/eval_claim_judge.py` | 36 例：supported 13/13、contradiction 20/20、unchecked 3/3、FP 0、FN 0；mean 9.13s | Phase 6 |
| 2026-11-27 | judge vs lexical | 13/13 vs 9/13；两者均 0 FP；judge 补回 4 个 paraphrase | Phase 6 |
| 2026-11-27 | `python scripts/eval_real_claim_support.py` | 31 题：30 有效（1 超时）；correct 25、wrong 5；correct supported 19/25；wrong rejected 3/5；wrong but supported 2；correct but unsupported 6；citation 23/30 | Phase 7 |
| 2026-11-27 | `pytest tests/test_real_claim_support_eval.py -q` | 3 passed | Phase 7 |
| 2026-11-27 | `pytest -q --ignore=tests/test_index_interruption.py` | 609 passed, 4 skipped | Phase 7 全量 |
| 2026-11-27 | `pytest tests/test_claim_judge_eval.py -q` | 3 passed | Phase 6 解析/汇总单测 |
| 2026-11-27 | `pytest -q --ignore=tests/test_index_interruption.py` | 594 passed, 4 skipped | Phase 6 全量 |

- 未覆盖项：真实答案评测用 table benchmark（31 题），不是 complex PDF；单模型单次运行，
  1 题 CLI 超时；长答案、多 claim、跨页/跨表冲突、严格 per-conversation 未覆盖；
  `1.2亿元` → `120,000,000元` 单位换算；review/abstain 表格质量与 claim 支持的联动；
  Web 审计详情页；审计保留策略。
- 手工观察：词面版 36 例 supported 9/13、contradiction 20/20、FP 0、FN 4（全 paraphrase）；
  LLM judge 36 例 supported 13/13、contradiction 20/20、unchecked 3/3、FP 0、FN 0，
  平均 9.13s/claim。真实表格 31 题：30 有效，correct 25/wrong 5；correct supported 19/25；
  wrong rejected 3/5；wrong but supported 2（一个值在表中重复，一个 raw OCR 本身错字）；
  correct but cited raw text unsupported 6（3 个数字不在 raw 片段、3 个 OCR 缺实体/日期）；
  citation 23/30。结论：纯文本 claim support 不足以验证表格行列关系。

## 交接与阻塞信息

- 当前进度：Phase 1-7 完成；全量 609 passed / 4 skipped，judge 36 例、真实表格 31 题
  均已完成；Phase 7 的 fixture/script/doc 已提交。
- 未决问题：是否继续做 **table-aware claim**（table_id + row/col + table_quality），
  这是真实评测暴露出的下一步；继续调词面阈值或加 judge 不会解决行列关系。
- 下一步：确认提交信息后提交并推送真实答案评测；若继续做功能，先设计 table-aware claim，
  用 `lookup_facts`/`table_grid` 验证单元格，review/abstain 表默认不给 supported。
