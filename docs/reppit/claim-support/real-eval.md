# Evaluation: 真实答案 claim-support（table benchmark）

- 日期：2026-11-27
- 模型：`opencode-go/deepseek-v4.1-flash`
- 数据：`tests/fixtures/claim_support/real_cases.jsonl`（31 题）
- 脚本：`scripts/eval_real_claim_support.py`
- 原始结果：`data/eval/real_claim_support/results.jsonl`（gitignored）

## 为什么用 table benchmark

complex PDF 的逐题 questions / evidence / judgments 和 `.cache/reader-*.py` 都不在仓库，
无法直接跑 20~30 题真实 reader 评测。改用现有 table benchmark：

- 21 道真实表格题（010/020/024/026/028/011/084）；
- 10 道对抗表（每张 synthetic 表 1 题）；
- 每题有 gold cell value、raw OCR text、table grid；
- reader 看图/表证据后输出 `value + answer + citation`；
- claim support 只使用 **raw OCR text**（独立于 grid），因此 reader 若抄了错位 grid，
  文本级 claim support 有可能抓到，也有可能抓不到——这正是要测的。

## 运行结果

31 题，30 题有效，1 题 CLI 超时（`syn-10`，5528s，已从延迟统计中排除）。

| 指标 | 结果 |
| --- | ---: |
| correct vs gold | 25/30 |
| wrong vs gold | 5/30 |
| correct 且 claim supported | 19/25 (0.76) |
| wrong 且 claim 被拒绝 | 3/5 (0.60) |
| **wrong 但 claim supported** | **2/5** |
| **correct 但 cited raw text 不支持** | **6/25** |
| citation 能在 raw text 中找到 | 23/30 (0.77) |
| 延迟（有效） | mean 26.94s / p50 14.38s / max 133.8s |

分类：

| kind | total | correct | supported | partial | unsupported | unchecked |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| real | 21 | 16 | 12 | 1 | 8 | 0 |
| synthetic | 10 | 9 | 9 | 0 | 0 | 1（timeout） |

## 错误分类

### 1. wrong 但 supported（2）

- `real-024-r2c1`：value `297` vs gold `236`；raw text 同一张表里同时有 `236` 和 `297`
  （Total 列），文本级覆盖 1.0。**claim support 验的是“文本里有没有”，不是“行/列是否对”**。
- `real-011-q106`：value `文物信息学算法原理` vs gold `生物信息学算法原理`；raw OCR 本身
  就是“文物”，所以 claim 被支持，但源 OCR 已经错了。**证据质量错误无法由文本支持纠正**。

### 2. correct 但 cited raw text 不支持（6）

- `real-020-r5c1`（22,429）、`real-020-r7c2`（129）、`real-024-r8c6`（8）：
  reader 可能用了 table grid，但提供的 raw OCR 片段里没有这些数字；**证据覆盖不足**。
- `real-084-q810`（Formosa）、`real-084-q813`（LG Chem.）、`real-084-q815`
  （April 25, 2017）：raw OCR 缺少/拼错实体或日期；**OCR 质量/覆盖不足**。
- 这些不是 claim support “误报”：它正确指出“你引用的 raw text 里没有这个值”。
  但它们说明 **correct vs gold ≠ cited evidence supports**，两个口径必须分开报告。

### 3. citation 有效性（23/30）

reader 的 quote 有 7 条无法在 raw text 中精确找到（换行、OCR 空格、截断）。
这验证了 `submit_answer` 的 quote 校验是必要的；但也说明 reader 引用不能默认可信。

## 结论

**真实表格问答上，纯文本 claim support 不够。**

原因不是阈值，而是两个结构性问题：

1. **表格关系**：同一数字可能在表里出现多次；文本包含该数字 ≠ 该行/列正确。
2. **证据覆盖/OCR**：reader 可能用 grid 回答，raw OCR 没有该值或本身错字；
   文本支持只能判断“引用的 raw text 是否包含”，不能判断“源表是否正确”。

因此下一步不应继续调 claim 阈值或加 LLM judge，而应做 **table-aware claim**：

- claim 带 `table_id + row_label + col_label`（或 `row/col` 坐标）；
- 用 `lookup_facts` / `table_grid` 验证单元格，而不是整段 raw text 覆盖；
- 用 `table_quality` 决定是否允许 `supported`；`review/abstain` 表默认不给
  `supported`；
- raw text 只做独立复核，不当结构化事实的唯一证据。

## 边界

- 31 题、单模型、单次运行；1 题 CLI 超时。
- synthetic 表只有 10 题，且 reader 从 raw text 回答正确，未复现 grid 错位误导。
- gold 是 cell value，不是人工 claim-support 标签；“correct but unsupported”不等于
  claim support 判错证据，而是 cited raw text 不足。
- 没有覆盖长答案、多 claim、跨页/跨表、冲突来源。

## 复现

```powershell
python scripts/eval_real_claim_support.py --limit 2   # smoke
python scripts/eval_real_claim_support.py             # 31 题
python scripts/eval_real_claim_support.py --json
pytest tests/test_real_claim_support_eval.py -q
```
